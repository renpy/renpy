# Copyright 2004-2026 Tom Rothamel <pytom@bishoujo.us>
#
# Permission is hereby granted, free of charge, to any person
# obtaining a copy of this software and associated documentation files
# (the "Software"), to deal in the Software without restriction,
# including without limitation the rights to use, copy, modify, merge,
# publish, distribute, sublicense, and/or sell copies of the Software,
# and to permit persons to whom the Software is furnished to do so,
# subject to the following conditions:
#
# The above copyright notice and this permission notice shall be
# included in all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
# EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
# MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
# NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE
# LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION
# OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION
# WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.


"""Tests for shader dialects, emitted source, fallback, and repeatable shader parts in renpy.gl2.gl2shadercache."""

import io
import re

import pytest

import renpy
from renpy.gl2 import gl2shader
from renpy.gl2 import gl2shadercache as shadercache


@pytest.fixture
def shader_parts(mocker):
    """
    Restores the set of registered shader parts when the test ends, so parts a test creates don't leak.
    """

    mocker.patch.dict(shadercache.shader_part)


def test_undeclared_legacy_syntax_is_inferred_as_oldest_dialect(shader_parts) -> None:
    """
    A part that declares no dialect but uses gl_FragColor is treated as GLSL ES 1.00, so games written
    before dialects existed keep working.
    """

    part = shadercache.ShaderPart(
        "test_gl2_shadercache.undeclared",
        variables="uniform float u__amount;",
        fragment_600="gl_FragColor.rgb *= u__amount;\n",
    )

    assert part.glsl == shadercache.DIALECTS[0]


@pytest.mark.parametrize("gles, version", [(True, 300), (False, 330)])
def test_modern_fragment_output_has_explicit_location(gles: bool, version: int) -> None:
    """
    Fragment shaders emitted in the modern dialect declare their output with an explicit location, for
    both the GLES and desktop profiles.
    """

    text = shadercache.source([], [], [], True, gles, version)

    assert "layout(location = 0) out vec4 fragment_color;" in text


@pytest.mark.parametrize(
    "gles, version, expected",
    [(True, 100, True), (False, 120, False), (True, 300, False), (False, 330, False)],
)
def test_derivatives_enable_extension_in_gles_100(gles: bool, version: int, expected: bool) -> None:
    """
    A fragment shader using dFdx enables GL_OES_standard_derivatives when emitted as GLSL ES 1.00, where
    derivatives need it, and not in the other dialects, where they're built in. The blur shader uses
    derivatives to measure how small its texture is drawn.
    """

    parts = [(0, "test", "fragment_color = vec4(dFdx(v_tex_coord), 0.0, 1.0);\n", 300)]
    text = shadercache.source([], parts, [], True, gles, version)

    assert ("#extension GL_OES_standard_derivatives : require" in text) == expected


@pytest.mark.parametrize("interpolation", ["flat", "noperspective"])
def test_interpolation_requires_modern_dialect(shader_parts, interpolation: str) -> None:
    """
    A part that uses flat or noperspective interpolation can't run in the oldest dialect, even when it
    is written in it, and says which feature requires the newer one.
    """

    part = shadercache.ShaderPart(
        "test_gl2_shadercache.minimum_" + interpolation,
        glsl=100,
        variables=f"{interpolation} varying vec2 v_test;",
        vertex_100="v_test = vec2(0.0);",
        fragment_100="gl_FragColor = vec4(v_test, 0.0, 1.0);",
    )

    assert part.minimum_dialect == 300
    assert part.minimum_feature == f"{interpolation} interpolation on v_test"


def test_failed_fallback_preserves_version(mocker, shader_parts, tmp_path) -> None:
    """
    When a shader fails to build and the fallback build fails too, the error is raised and the cache keeps
    the version it started with, rather than staying lowered by the failed fallback.

    Program is replaced with a class whose load always fails, as the real one needs a GL context.
    """

    class FailingProgram:
        def __init__(self, *args) -> None:
            pass

        def load(self) -> None:
            raise gl2shader.ShaderError("test shader failure")

    name = "test_gl2_shadercache.fallback_failure"
    shadercache.ShaderPart(name, glsl=100)
    shadercache.ShaderPart(renpy.config.default_shader, glsl=100)  # The cache always adds the default shader.
    mocker.patch.object(gl2shader, "Program", FailingProgram)

    cache = shadercache.ShaderCache(str(tmp_path / "shaders.txt"), True, 300)

    with pytest.raises(gl2shader.ShaderError):
        cache.get((name,))

    assert cache.version == 300


@pytest.mark.parametrize(
    ("written", "expanded"),
    [("tex1__to_crop", "tex1_OP_to_crop"), ("tex0__res", "tex0_OP_res"), ("u_markup__res", "u_markup_OP_res")],
)
def test_operation_suffix_expands_for_tex_and_u_names(shader_parts, written: str, expanded: str) -> None:
    """
    A double-underscore operation suffix on a texN sampler expands like one on a u_ uniform, so shaders can
    write tex1__to_crop to get the transform into a cropped texture's coordinates. The expanded name is what
    the uniform setter parses the operation from.
    """

    part = shadercache.ShaderPart(
        "test_gl2_shadercache.operation_" + written,
        glsl=300,
        variables=f"uniform sampler2D tex0;\nuniform sampler2D tex1;\nuniform vec4 {written};",
        vertex_200=f"gl_Position.xy += {written}.xy;",
    )

    assert expanded in part.uniforms
    assert written not in part.uniforms
    assert any(expanded in text for _priority, _name, text in part.vertex_parts)


@pytest.mark.parametrize(
    "keyword, expanded",
    [
        ("default_u__amount", "u_test_gl2_shadercache_defaults_amount"),
        ("default_u_test_gl2_shadercache_defaults_amount", "u_test_gl2_shadercache_defaults_amount"),
    ],
)
def test_default_keyword_names_uniform(shader_parts, keyword: str, expanded: str) -> None:
    """
    A default_ keyword argument gives the default for the uniform named by the rest of the keyword, which is
    expanded like other shader part names, so a part can name its own local uniform with u__.
    """

    part = shadercache.ShaderPart(
        "test_gl2_shadercache.defaults",
        glsl=300,
        variables="uniform float u__amount;",
        fragment_600="fragment_color.rgb *= u__amount;\n",
        **{keyword: 0.5},
    )

    assert part.uniform_defaults == {expanded: 0.5}


@pytest.mark.parametrize(
    "variables, keyword",
    [
        ("uniform float u__amount;", "default_u__missing"),
        ("uniform sampler2D u__mask;", "default_u__mask"),
        ("uniform vec2 u__mask__res;", "default_u__mask"),
        ("uniform vec4 u__color__premul;", "default_u_test_gl2_shadercache_bad_default_color_OP_premul"),
        ("uniform float u_time;", "default_u_time"),
    ],
)
def test_default_rejected_for_undeclared_or_sampler_uniform(shader_parts, variables: str, keyword: str) -> None:
    """
    A default that couldn't be used is an error when the part is registered, rather than being silently ignored
    or failing when the shader is drawn: one for a name that isn't a uniform of the part, including the internal
    name of a uniform with an operation (whose default is looked up by its base name), one for a texture (a
    sampler, or the base of a texture operation like __res), which can't be supplied without loading it, and one
    for a uniform Ren'Py supplies itself, which always wins over a default.
    """

    with pytest.raises(Exception, match="default_"):
        shadercache.ShaderPart(
            "test_gl2_shadercache.bad_default",
            glsl=300,
            variables=variables,
            fragment_600="fragment_color.rgb *= 1.0;\n",
            **{keyword: 0.5},
        )


def test_uniform_defaults_merge_with_first_part_winning(shader_parts) -> None:
    """
    The defaults of a shader combine those of its parts. When two parts give a default for the same uniform,
    which uniforms with the same name are shared between parts, the first part in the shader's order wins.
    """

    shadercache.ShaderPart(
        "test_gl2_shadercache.first",
        glsl=300,
        variables="uniform float u_shared;\nuniform float u_first;",
        fragment_600="fragment_color.rgb *= u_shared * u_first;\n",
        default_u_shared=1.0,
        default_u_first=2.0,
    )

    shadercache.ShaderPart(
        "test_gl2_shadercache.second",
        glsl=300,
        variables="uniform float u_shared;\nuniform float u_second;",
        fragment_600="fragment_color.rgb *= u_shared * u_second;\n",
        default_u_shared=3.0,
        default_u_second=4.0,
    )

    defaults = shadercache.get_uniform_defaults(("test_gl2_shadercache.first", "test_gl2_shadercache.second"))

    assert defaults == {"u_shared": 1.0, "u_first": 2.0, "u_second": 4.0}


def test_defaults_do_not_change_cache_digest(shader_parts) -> None:
    """
    A default doesn't change the GLSL a part produces, so it doesn't change the digest used to find cached
    program binaries. Otherwise, adding a default would needlessly discard the cached programs.
    """

    def make_part(**kwargs):
        return shadercache.ShaderPart(
            "test_gl2_shadercache.digest",
            glsl=300,
            variables="uniform float u__amount;",
            fragment_600="fragment_color.rgb *= u__amount;\n",
            **kwargs,
        )

    assert make_part().cache_digest == make_part(default_u__amount=lambda: 0.5).cache_digest


def test_default_for_operation_uniform_uses_base_name(shader_parts) -> None:
    """
    A uniform declared with an operation, like u__color__premul, is computed from the uniform without the
    operation, so its default is given for that base name, which is how the uniform setter looks it up.
    """

    part = shadercache.ShaderPart(
        "test_gl2_shadercache.premul",
        glsl=300,
        variables="uniform vec4 u__color__premul;",
        fragment_600="fragment_color *= u__color__premul;\n",
        default_u__color=(1.0, 0.5, 0.5, 1.0),
    )

    assert part.uniform_defaults == {"u_test_gl2_shadercache_premul_color": (1.0, 0.5, 0.5, 1.0)}


# =============================
# == Repeatable shader parts ==
# =============================

# The suffixes of the names local to the outermost and next instances of the part made by make_tint.
TINT_0 = "_LOCAL_test_repeat_DOT_tint_0"
TINT_1 = "_LOCAL_test_repeat_DOT_tint_1"


def make_tint(name: str = "test_repeat.tint", local: object = ("u_tint",), **kwargs: object) -> shadercache.ShaderPart:
    """
    Registers a part that multiplies the color by u_tint, which is local, and by u_shared, which isn't.
    """

    arguments = {
        "variables": "uniform vec4 u_tint;\nuniform vec4 u_shared;",
        "fragment_300": "fragment_color *= u_tint * u_shared;\n",
    }

    return shadercache.ShaderPart(name, glsl=300, local=local, **(arguments | kwargs))


@pytest.fixture
def make_sources(mocker, shader_parts, tmp_path):
    """
    Returns a function that takes the names of shader parts, and returns the vertex and fragment source a ShaderCache
    generates for them. The default shader is registered as an empty part, so that only the parts given matter.

    Program is replaced with a class that only records its source, as the real one needs a GL context.
    """

    class RecordingProgram:
        def __init__(self, name: tuple[str, ...], vertex: str, fragment: str) -> None:
            self.name = name
            self.vertex = vertex
            self.fragment = fragment

        def load(self) -> None:
            pass

    shadercache.ShaderPart(renpy.config.default_shader, glsl=300)
    mocker.patch.object(gl2shader, "Program", RecordingProgram)

    def rv(*partnames: str) -> tuple[str, str]:
        cache = shadercache.ShaderCache(str(tmp_path / "shaders.txt"), True, 300)
        program = cache.get(partnames)

        return program.vertex, program.fragment

    return rv


@pytest.mark.parametrize(
    "local, repeatable, local_uniforms",
    [
        pytest.param(None, False, set(), id="none"),
        pytest.param([], True, set(), id="empty"),
        pytest.param(["u_tint"], True, {"u_tint"}, id="uniform"),
    ],
)
def test_local_makes_part_repeatable(
    shader_parts, local: list[str] | None, repeatable: bool, local_uniforms: set[str]
) -> None:
    """
    Any list given as local, even an empty one, makes a part repeatable. Uniforms not in it are shared.
    """

    part = make_tint(local=local)

    assert part.repeatable == repeatable
    assert part.local_uniforms == local_uniforms
    assert part.shared_uniforms == {"u_tint", "u_shared"} - local_uniforms


@pytest.mark.parametrize(
    "local, message",
    [
        pytest.param("u_tint", "must be a list", id="string"),
        pytest.param([3], "not a name", id="not_a_string"),
        pytest.param(["u_tint;"], "not a name", id="not_an_identifier"),
        pytest.param(["a_weight"], "attributes", id="attribute"),
        pytest.param(["a__offset"], "attributes", id="part_attribute"),
        pytest.param(["a_position"], "attributes", id="undeclared_attribute"),
        pytest.param(["u_time"], "supplied by", id="supplied_uniform"),
        pytest.param(["tex0"], "supplied by", id="supplied_texture"),
        pytest.param(["gl_Position"], "supplied by", id="gl_name"),
        pytest.param(["fragment_color"], "supplied by", id="output"),
        pytest.param(["u_tint__premul"], "operation", id="operation"),
        pytest.param(["u_tint_OP_premul"], "operation", id="expanded_operation"),
        pytest.param(["u_blend_OP"], "operation", id="ends_like_operation"),
        pytest.param(["u_missing"], "not a uniform", id="undeclared_uniform"),
        pytest.param(["missing"], "doesn't use", id="unused"),
        pytest.param(["x"], "doesn't use", id="swizzle"),
        pytest.param(["commented"], "doesn't use", id="comment"),
    ],
)
def test_local_rejects_names_that_cannot_be_local(shader_parts, local: object, message: str) -> None:
    """
    A name in local that could never work is an error when the part is registered, rather than when it's drawn. A
    string would otherwise be read as a list of letters.
    """

    with pytest.raises(Exception, match=message):
        make_tint(
            local=local,
            variables="""
                uniform vec4 u_tint;
                uniform vec4 u_tint__premul;
                uniform vec4 u_blend_OP;
                uniform float u_time;
                uniform sampler2D tex0;
                in vec4 a_weight;
                in vec4 a__offset;
            """,
            vertex_300="gl_Position += a_weight + a__offset + a_position;\n",
            fragment_300="""
                fragment_color *= u_tint * u_tint__premul * u_blend_OP * u_time;
                fragment_color *= texture(tex0, vec2(0.0)).x; // commented
            """,
        )


@pytest.mark.parametrize("name", ["test_OP_repeat", "OP.repeat", "test.OP", "test_DOT_repeat"])
def test_repeatable_part_name_cannot_contain_separator(shader_parts, name: str) -> None:
    """
    Instance names contain the name of the part, so one that would add the _OP_ that separates a uniform from its
    operation is rejected. So is one with the _DOT_ that replaces a dot, as test_DOT_repeat would have the same instance
    names as test.repeat. This is only checked for repeatable parts, as such names otherwise work.
    """

    with pytest.raises(Exception, match="as a word"):
        make_tint(name)

    assert not make_tint(name, local=None).repeatable


def test_only_repeatable_parts_keep_duplicates(shader_parts, tmp_path) -> None:
    """
    The key of a shader has one copy of an ordinary part, and as many copies of a repeatable part as were listed. A
    key is saved to shaders.txt, so normalizing it again must not change it.
    """

    make_tint("test_repeat.a")
    make_tint("test_repeat.b", local=None)
    cache = shadercache.ShaderCache(str(tmp_path / "shaders.txt"), True, 300)

    key = cache._normalize_partnames(("test_repeat.b", "test_repeat.a", "test_repeat.b", "test_repeat.a"))

    expected = ["test_repeat.a", "test_repeat.a", "test_repeat.b", renpy.config.default_shader]
    assert key == tuple(sorted(expected))
    assert cache._normalize_partnames(key) == key


def test_minus_removes_every_instance(shader_parts, tmp_path) -> None:
    """
    A name beginning with "-" removes all copies of a repeatable part, whether they're listed before or after it.
    """

    make_tint()
    cache = shadercache.ShaderCache(str(tmp_path / "shaders.txt"), True, 300)

    key = cache._normalize_partnames(("test_repeat.tint", "-test_repeat.tint", "test_repeat.tint"))

    assert key == (renpy.config.default_shader,)


def test_instances_have_separate_names(make_sources) -> None:
    """
    Each instance has its own uniforms, varyings, and GLSL variables, while shared uniforms are declared once. Names
    are only replaced as whole words: a longer name that begins with a local one, and a swizzle that's spelled the same
    as one, aren't changed. An operation remains at the end of the name, which is where the uniform setter looks for it.
    """

    make_tint(
        local=["u_tint", "amount", "x"],
        variables="""
            uniform vec4 u_tint;
            uniform vec4 u_tint__premul;
            uniform vec4 u_tint_extra;
            out float v__fade;
        """,
        vertex_300="v__fade = a_position.x + a_position. /* x */ x;\n",
        fragment_300="""
            float amount = v__fade;
            float x;
            // A comment that ends with a period isn't the start of a swizzle.
            x = amount;
            vec4 l__color = u_tint * u_tint__premul * u_tint_extra.x;
            fragment_color *= l__color * x;
        """,
    )

    vertex, fragment = make_sources("test_repeat.tint", "test_repeat.tint")

    for suffix in (TINT_0, TINT_1):
        assert f"out float v_test_repeat_tint_fade{suffix};" in vertex
        assert f"v_test_repeat_tint_fade{suffix} = a_position.x + a_position. /* x */ x;" in vertex
        assert f"in float v_test_repeat_tint_fade{suffix};" in fragment
        assert f"uniform vec4 u_tint{suffix};" in fragment
        assert f"uniform vec4 u_tint{suffix}_OP_premul;" in fragment
        assert f"float amount{suffix} = v_test_repeat_tint_fade{suffix};" in fragment
        assert f"\n            x{suffix} = amount{suffix};" in fragment
        assert (
            f"vec4 l_test_repeat_tint_color{suffix} = "
            f"u_tint{suffix} * u_tint{suffix}_OP_premul * u_tint_extra.x;"
        ) in fragment
        assert f"fragment_color *= l_test_repeat_tint_color{suffix} * x{suffix};" in fragment

    assert fragment.count("uniform vec4 u_tint_extra;") == 1
    assert "uniform vec4 u_tint;" not in fragment


def test_instances_run_innermost_first_within_priority(make_sources) -> None:
    """
    In both stages, the instances of a part run from the innermost to the outermost, as nested transforms apply. All
    of the instances run at one priority before any run at the next, and parts with the same priority run in name order.
    Three instances are used so that sorting by the text, which contains the depth, would not give the same order.
    """

    make_tint(
        "test_repeat.a",
        variables="uniform float u_tint;",
        vertex_100="gl_Position *= u_tint;\n",
        vertex_200="gl_Position += u_tint;\n",
        fragment_300="fragment_color *= u_tint;\n",
        fragment_400="fragment_color += u_tint;\n",
    )
    make_tint("test_repeat.b", local=None, variables="", fragment_300="fragment_color *= 0.5;\n")

    vertex, fragment = make_sources("test_repeat.a", "test_repeat.a", "test_repeat.b", "test_repeat.a")

    steps = re.findall(r"gl_Position (.)= u_tint_LOCAL_test_repeat_DOT_a_(\d);", vertex)
    assert steps == [("*", "2"), ("*", "1"), ("*", "0"), ("+", "2"), ("+", "1"), ("+", "0")]

    steps = re.findall(r"fragment_color (.)= (?:u_tint_LOCAL_test_repeat_DOT_a_)?([\d.]+);", fragment)
    assert steps == [("*", "2"), ("*", "1"), ("*", "0"), ("*", "0.5"), ("+", "2"), ("+", "1"), ("+", "0")]


def test_functions_are_repeated_only_when_they_use_local_names(make_sources) -> None:
    """
    GLSL doesn't allow a function to be defined twice, so functions that are the same in each instance are included
    once, even if a comment mentions a local name. Functions that use a local name are included for each instance, with
    their own names.
    """

    make_tint(
        vertex_functions="// Not u_tint or l__apply.\nfloat test_half(float f) { return f * 0.5; }\n",
        vertex_300="gl_Position *= test_half(1.0);\n",
        fragment_functions="vec4 l__apply(vec4 c) { return c * u_tint; }\n",
        fragment_300="fragment_color = l__apply(fragment_color);\n",
    )

    vertex, fragment = make_sources("test_repeat.tint", "test_repeat.tint")

    assert vertex.count("float test_half(float f)") == 1
    assert fragment.count("vec4 l_test_repeat_tint_apply") == 2

    for suffix in (TINT_0, TINT_1):
        assert f"vec4 l_test_repeat_tint_apply{suffix}(vec4 c) {{ return c * u_tint{suffix}; }}" in fragment


def test_part_names_that_differ_by_separator_have_separate_instances(shader_parts) -> None:
    """
    Parts named a.b and a_b can be used in the same shader, so the names of their instances must not collide.
    """

    dotted = make_tint("test_repeat.tint")
    underscored = make_tint("test_repeat_tint")

    assert dotted.instance_name("u_tint", 0) != underscored.instance_name("u_tint", 0)


@pytest.mark.parametrize(
    "parents, depth",
    [((), 0), (("test_repeat.tint",), 1), (("test_repeat.tint", "other", "test_repeat.tint"), 2)],
)
def test_local_uniform_goes_to_instance_of_render(shader_parts, parents: tuple[str, ...], depth: int) -> None:
    """
    A Render that lists a repeatable part gives its local uniforms to the instance it creates, which is numbered by how
    many of the Renders that contain it list the part. The virtual size that's added for a texture uniform follows
    it. The uniforms given aren't modified, as Renders are cached and can be drawn at more than one depth.
    """

    make_tint()
    uniforms = {"u_tint": 1, "u_tint_OP_virtual_size": 2, "u_shared": 3, "u_other": 4}
    original = dict(uniforms)

    rv = shadercache.localize_uniforms(uniforms, parents, ("test_repeat.tint",))

    name = f"u_tint_LOCAL_test_repeat_DOT_tint_{depth}"
    assert rv == {name: 1, name + "_OP_virtual_size": 2, "u_shared": 3, "u_other": 4}
    assert uniforms == original


@pytest.mark.parametrize("shaders", [None, ("test_repeat.other", "test_repeat.unknown")])
def test_local_uniform_is_ordinary_when_part_not_listed(shader_parts, shaders: tuple[str, ...] | None) -> None:
    """
    A Render that sets a local uniform without listing the part, such as one between two that do, sets the ordinary
    uniform with that name, and so can't change the instances.
    """

    make_tint()
    make_tint("test_repeat.other", local=None)

    assert shadercache.localize_uniforms({"u_tint": 1}, ("test_repeat.tint",), shaders) == {"u_tint": 1}


def test_uniform_local_to_two_parts_goes_to_both(shader_parts) -> None:
    """
    When one Render lists two parts that declare a uniform local, both get the value, each at its own depth.
    """

    make_tint("test_repeat.a")
    make_tint("test_repeat.b")

    rv = shadercache.localize_uniforms({"u_tint": 1}, ("test_repeat.b",), ("test_repeat.a", "test_repeat.b"))

    assert rv == {"u_tint_LOCAL_test_repeat_DOT_a_0": 1, "u_tint_LOCAL_test_repeat_DOT_b_1": 1}


@pytest.mark.parametrize("local", [None, []])
def test_uniform_local_to_one_part_is_still_shared_with_another(shader_parts, local: list[str] | None) -> None:
    """
    When one Render lists a part that declares a uniform local and another that shares it, whether or not the second
    is repeatable, the ordinary uniform is set as well as the instance's.
    """

    make_tint("test_repeat.a")
    make_tint("test_repeat.b", local=local)

    rv = shadercache.localize_uniforms({"u_tint": 1}, (), ("test_repeat.a", "test_repeat.b"))

    assert rv == {"u_tint_LOCAL_test_repeat_DOT_a_0": 1, "u_tint": 1}


def test_each_instance_has_default_for_local_uniform(shader_parts) -> None:
    """
    The default of a local uniform applies to every instance, under the name of the instance's uniform. The default of
    a shared uniform keeps its name.
    """

    make_tint(default_u_tint=0.5, default_u_shared=2.0)

    defaults = shadercache.get_uniform_defaults(("test_repeat.tint", "test_repeat.tint"))

    assert defaults == {"u_tint" + TINT_0: 0.5, "u_tint" + TINT_1: 0.5, "u_shared": 2.0}


def test_local_changes_cache_digest(shader_parts) -> None:
    """
    Changing local changes the GLSL generated for a part, so the digest used to find cached program binaries changes
    with it, even when no names are local. The order of the names doesn't matter.
    """

    digests = [make_tint(local=i).cache_digest for i in (None, [], ["u_tint"], ["u_tint", "u_shared"])]

    assert len(set(digests)) == 4
    assert make_tint(local=["u_shared", "u_tint"]).cache_digest == digests[-1]


def test_loading_does_not_add_instances(mocker, make_sources, tmp_path) -> None:
    """
    Names saved in shaders.txt were already filtered, so loading them through a config.shader_part_filter that appends
    a repeatable part doesn't add another instance to them. Otherwise, a new shader with one more instance would be
    compiled and saved each time the game starts. A line without the part, as from before the filter was added, gets
    one instance.
    """

    make_tint()
    make_tint("test_repeat.other", local=None)

    mocker.patch.object(renpy.config, "shader_part_filter", lambda names: names + ("test_repeat.tint",))
    mocker.patch.dict(shadercache.shader_part_filter_cache, clear=True)
    mocker.patch.object(
        renpy.loader,
        "load",
        lambda filename: io.BytesIO(b"test_repeat.other\ntest_repeat.tint test_repeat.tint\n"),
    )

    cache = shadercache.ShaderCache(str(tmp_path / "shaders.txt"), True, 300)
    cache.load()

    assert {i.count("test_repeat.tint") for i in cache.cache if "test_repeat.other" in i} == {1}
    assert {i.count("test_repeat.tint") for i in cache.cache if "test_repeat.other" not in i} == {2}
    assert not cache.missing


# Ordered parts, with _first and _last text.


def make_ordered(name: str, **kwargs: object) -> shadercache.ShaderPart:
    """
    Registers a repeatable part with a local float u_tint, used by text at every place a part can put it, so the order
    the text runs in can be read from the generated source.
    """

    letter = name.rpartition(".")[2]
    arguments = {
        "variables": "uniform float u_tint;",
        "vertex_first": f"gl_Position.x += {letter}_first(u_tint);\n",
        "vertex_300": f"gl_Position.x += {letter}_300(u_tint);\n",
        "vertex_last": f"gl_Position.x += {letter}_last(u_tint);\n",
        "fragment_first": f"fragment_color.r += {letter}_first(u_tint);\n",
        "fragment_300": f"fragment_color.r += {letter}_300(u_tint);\n",
        "fragment_last": f"fragment_color.r += {letter}_last(u_tint);\n",
    }

    return shadercache.ShaderPart(name, glsl=300, local=["u_tint"], **(arguments | kwargs))


def run_order(text: str) -> list[tuple[str, str, str]]:
    """
    Returns (part, block, depth) for each block of text make_ordered generates, in the order it's in `text`.
    """

    return re.findall(r"\b(\w)_(first|300|last)\(u_tint_LOCAL_test_order_DOT_\w_(\d)\)", text)


@pytest.mark.parametrize("keyword", ["vertex_first", "vertex_last", "fragment_first", "fragment_last"])
def test_first_and_last_need_local(shader_parts, keyword: str) -> None:
    """
    Only a repeatable part can have _first or _last text, as it's ordered by the nesting of instances. A part that's
    rejected for this doesn't replace one registered earlier under its name.
    """

    original = make_tint()

    with pytest.raises(Exception, match=f"{keyword} can only be given to a shader part that is given local"):
        make_tint(local=None, **{keyword: "fragment_color *= 0.5;\n"})

    assert shadercache.shader_part["test_repeat.tint"] is original


@pytest.mark.parametrize("keyword", ["fragment_last_200", "fragment_lastx", "vertex_first200"])
def test_first_and_last_take_no_priority(shader_parts, keyword: str) -> None:
    """
    Only the bare forms of _first and _last are accepted, so a priority isn't silently ignored.
    """

    with pytest.raises(Exception, match="must be of the form"):
        make_tint(**{keyword: "fragment_color *= 0.5;\n"})


def test_ordered_parts_keep_nesting_order_in_key(shader_parts, tmp_path) -> None:
    """
    The key of a shader keeps the instances of parts with _first or _last text in the order they're listed, after
    the other parts, which are sorted, including repeatable parts without such text. So nesting the ordered parts
    differently gives a different key, and normalizing a key again leaves it as it is, as it's saved in shaders.txt.
    """

    make_ordered("test_order.b")
    make_ordered("test_order.a")
    make_tint("test_order.plain", local=None)
    make_tint("test_order.repeat")
    cache = shadercache.ShaderCache(str(tmp_path / "shaders.txt"), True, 300)

    def normalize(*names: str) -> tuple[str, ...]:
        return cache._normalize_partnames(tuple("test_order." + i for i in names))

    key = normalize("b", "repeat", "plain", "a", "repeat", "b")
    unordered = tuple(
        sorted(["test_order.plain", "test_order.repeat", "test_order.repeat", renpy.config.default_shader])
    )

    assert key == unordered + ("test_order.b", "test_order.a", "test_order.b")
    assert cache._normalize_partnames(key) == key
    assert normalize("a", "b", "b") != normalize("b", "a", "b")


def test_first_and_last_run_in_nesting_order(make_sources) -> None:
    """
    _first text runs from the outermost instance to the innermost, before any text with a priority, and _last text runs
    from the innermost to the outermost, after it. This follows the nesting of different parts as well as of the
    instances of one part. Text with a priority still runs in priority, then name, order.
    """

    make_ordered("test_order.a")
    make_ordered("test_order.b")

    vertex, fragment = make_sources("test_order.a", "test_order.b", "test_order.a")

    expected = [
        ("a", "first", "0"),
        ("b", "first", "0"),
        ("a", "first", "1"),
        ("a", "300", "1"),
        ("a", "300", "0"),
        ("b", "300", "0"),
        ("a", "last", "1"),
        ("b", "last", "0"),
        ("a", "last", "0"),
    ]

    assert run_order(vertex) == expected
    assert run_order(fragment) == expected


def test_function_order_does_not_depend_on_nesting(make_sources) -> None:
    """
    Functions are included in the order of the parts' names, however ordered parts are nested, so that a part can call
    a function another part defines whichever is outermost.
    """

    for i in ("a", "b"):
        make_ordered("test_order." + i, fragment_functions=f"float test_order_{i}(float f) {{ return f; }}\n")

    def function_order(fragment: str) -> list[str]:
        return re.findall(r"float test_order_(\w)\(", fragment)

    assert function_order(make_sources("test_order.a", "test_order.b")[1]) == ["a", "b"]
    assert function_order(make_sources("test_order.b", "test_order.a")[1]) == ["a", "b"]


def test_nesting_order_changes_program_binary_keys(make_sources, tmp_path) -> None:
    """
    Shaders that nest ordered parts differently generate different code, so the keys and recipes used to find cached
    program binaries must differ too, or one nesting would use the other's program.
    """

    make_ordered("test_order.a")
    make_ordered("test_order.b")
    cache = shadercache.ShaderCache(str(tmp_path / "shaders.txt"), True, 300)

    keys = [cache._normalize_partnames(i) for i in (("test_order.a", "test_order.b"), ("test_order.b", "test_order.a"))]

    assert shadercache.shader_program_key(keys[0], 300) != shadercache.shader_program_key(keys[1], 300)
    assert shadercache.shader_recipe_digest(keys[0], True, 300) != shadercache.shader_recipe_digest(keys[1], True, 300)


@pytest.mark.parametrize("added", [(), ("test_order.c", "-test_order.c")], ids=["reversed", "reversed_and_removed"])
def test_loading_keeps_order_of_ordered_parts(mocker, make_sources, tmp_path, added: tuple[str, ...]) -> None:
    """
    Names saved in shaders.txt were already filtered, so loading them through a config.shader_part_filter that reverses
    the ordered parts keeps the saved order, rather than compiling the other nesting each time the game starts. An
    ordered part the filter adds along with its "-" name never reaches the shader, so it doesn't stop the order from
    being kept.
    """

    make_ordered("test_order.a")
    make_ordered("test_order.b")
    make_ordered("test_order.c")

    mocker.patch.object(renpy.config, "shader_part_filter", lambda names: tuple(reversed(names)) + added)
    mocker.patch.dict(shadercache.shader_part_filter_cache, clear=True)
    mocker.patch.object(renpy.loader, "load", lambda filename: io.BytesIO(b"test_order.a test_order.b\n"))

    cache = shadercache.ShaderCache(str(tmp_path / "shaders.txt"), True, 300)
    cache.load()

    orders = {tuple(i for i in program.name if i.startswith("test_order.")) for program in cache.cache.values()}

    assert orders == {("test_order.a", "test_order.b")}
    assert not cache.missing
