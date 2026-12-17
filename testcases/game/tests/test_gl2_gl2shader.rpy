# This file tests the GLSL dialects shader parts can be written in, the
# translation between them, and repeatable shader parts.

# ==============
# == Fixtures ==
# ==============

init python:

    def test_shaders__cache():
        """
        Returns the shader cache of the renderer. The testcases that use it need a GL2 renderer, so this
        fails, rather than letting them pass without checking anything, when there isn't one.
        """

        cache = getattr(renpy.display.draw, "shader_cache", None)
        assert cache is not None, "The renderer has no shader cache, so shaders can't be compiled."

        return cache

    def test_shaders__compile(*parts):
        """
        Compiles a shader built from `parts` through the real shader cache, and returns the error
        message, or None if it compiled.
        """

        try:
            test_shaders__cache().get(tuple(parts))
        except Exception as e:
            return str(e)

        return None

    renpy.register_shader(
        "test_shaders.modern", glsl=300,
        variables="uniform float u__amount;",
        fragment_600="fragment_color.rgb *= u__amount;\n",
    )

    renpy.register_shader(
        "test_shaders.legacy", glsl=100,
        variables="uniform float u__amount;",
        fragment_600="gl_FragColor.rgb *= u__amount;\n",
    )

    # GLSL ES 3.00 features: textureSize, integer arithmetic, and a loop whose
    # bound isn't a constant expression.
    renpy.register_shader(
        "test_shaders.es3", glsl=300,
        variables="uniform sampler2D tex0;\nuniform int u__taps;",
        fragment_600="""
            ivec2 l__size = textureSize(tex0, 0);
            vec4 l__acc = vec4(0.0);
            for (int l__i = 0; l__i < u__taps; l__i += 1) {
                l__acc += fragment_color;
            }
            fragment_color = l__acc / float(max(u__taps * l__size.x, 1));
        """,
    )

    # Legacy syntax that doesn't declare a dialect.
    renpy.register_shader(
        "test_shaders.undeclared",
        variables="uniform float u__amount;",
        fragment_600="gl_FragColor.rgb *= u__amount;\n",
    )

    # A shader-local uniform that is only referenced inside helper functions.
    renpy.register_shader(
        "test_shaders.helper", glsl=300,
        variables="uniform float u__amount;",
        vertex_functions="""
            vec4 test_shaders_helper_scale_vertex(vec4 position) {
                return position * u__amount;
            }
        """,
        fragment_functions="""
            vec4 test_shaders_helper_scale(vec4 color) {
                return color * u__amount;
            }
        """,
        vertex_600="gl_Position = test_shaders_helper_scale_vertex(gl_Position);\n",
        fragment_600="fragment_color = test_shaders_helper_scale(fragment_color);\n",
    )

    # A repeatable part that multiplies the color, then adds to it, so the order the instances run in matters. This uses
    # every kind of local name: a uniform, a varying, a GLSL variable, and functions, in both stages.
    renpy.register_shader(
        "test_shaders.layer", glsl=300, local=["u__multiply", "u__add", "layer_color"],
        variables="""
            uniform vec4 u__multiply;
            uniform vec4 u__add;
            out vec4 v__add;
        """,
        vertex_functions="vec4 l__get_add() { return u__add; }",
        vertex_300="v__add = l__get_add();\n",
        fragment_functions="vec4 l__multiply(vec4 color) { return color * u__multiply; }",
        fragment_300="""
            vec4 layer_color = l__multiply(fragment_color);
            fragment_color = layer_color + v__add;
        """,
        default_u__multiply=(0.0, 0.0, 0.0, 1.0),
        default_u__add=(0.0, 1.0, 0.0, 0.0),
    )

    # A repeatable part in the older dialect.
    renpy.register_shader(
        "test_shaders.legacy_layer", glsl=100, local=["u__add"],
        variables="uniform vec4 u__add;",
        fragment_300="gl_FragColor += u__add;\n",
    )

    # A repeatable part with nothing local, that changes red to blue, blue to green, and green to red.
    renpy.register_shader(
        "test_shaders.rotate", glsl=300, local=[],
        fragment_functions="vec4 test_shaders_rotate(vec4 color) { return color.gbra; }",
        fragment_300="fragment_color = test_shaders_rotate(fragment_color);\n",
    )

    # A repeatable part that multiplies the color, then adds to it, in fragment_last, so that each instance does both
    # before the next one runs. The amount to add is copied in fragment_first, to check that a variable it declares can
    # be used later. vertex_first is only there to check that it compiles.
    renpy.register_shader(
        "test_shaders.last_layer", glsl=300, local=["u__multiply", "u__add"],
        variables="""
            uniform vec4 u__multiply;
            uniform vec4 u__add;
        """,
        vertex_first="vec4 l__vertex_add = u__add;\n",
        fragment_first="vec4 l__add = u__add;\n",
        fragment_last="fragment_color = fragment_color * u__multiply + l__add;\n",
        default_u__multiply=(1.0, 1.0, 1.0, 1.0),
        default_u__add=(0.0, 0.0, 0.0, 0.0),
    )

    # A repeatable part that changes red to blue, blue to green, and green to red, in fragment_last.
    renpy.register_shader(
        "test_shaders.last_rotate", glsl=300, local=[],
        fragment_last="fragment_color = fragment_color.gbra;\n",
    )

    # A repeatable part that adds the color of a texture, if its operations match its virtual size, which is given as
    # a uniform. The resolution depends on the size of the window, but its aspect ratio doesn't.
    renpy.register_shader(
        "test_shaders.stamp", glsl=300, local=["u__tex", "u__size"],
        variables="""
            uniform sampler2D u__tex;
            uniform vec2 u__tex__res;
            uniform vec2 u__tex__virtual_size;
            uniform vec2 u__size;
        """,
        fragment_300="""
            if (distance(u__tex__virtual_size, u__size) < 0.5
                    && abs(u__tex__res.x / u__tex__res.y - u__size.x / u__size.y) < 0.1) {
                fragment_color.rgb += texture(u__tex, vec2(0.5, 0.5)).rgb;
            }
        """,
    )

    class test_shaders__SizedSolid(renpy.Displayable):
        """
        A solid that is always `size`, for use as a texture uniform.
        """

        def __init__(self, color, size):
            super(test_shaders__SizedSolid, self).__init__()
            self.child = Solid(color)
            self.size = size

        def render(self, width, height, st, at):
            width, height = self.size
            rv = renpy.Render(width, height)
            rv.blit(renpy.render(self.child, width, height, st, at), (0, 0))
            return rv

    class test_shaders__Mesh(renpy.Displayable):
        """
        Draws `child` into a mesh with a Render that itself lists the `shader` part and sets `uniforms`. A transform
        can't do this, as it puts them on a Render that contains the mesh.
        """

        def __init__(self, child, shader, **uniforms):
            super(test_shaders__Mesh, self).__init__()
            self.child = renpy.displayable(child)
            self.shader = shader
            self.uniforms = uniforms

        def render(self, width, height, st, at):
            cr = renpy.render(self.child, width, height, st, at)
            rv = renpy.Render(*cr.get_size())
            rv.mesh = True
            rv.add_shader("renpy.texture")
            rv.add_shader(self.shader)
            for k, v in self.uniforms.items():
                rv.add_uniform(k, v)
            rv.blit(cr, (0, 0))
            return rv

    def test_shaders__layer(child, multiply=None, add=None, **kwargs):
        """
        Applies the test_shaders.layer part to `child`. `multiply` and `add` are RGB tuples, or None to leave the
        uniform unset.
        """

        if multiply is not None:
            kwargs["u_test_shaders_layer_multiply"] = multiply + (1.0,)

        if add is not None:
            kwargs["u_test_shaders_layer_add"] = add + (0.0,)

        return Transform(child, shader="test_shaders.layer", **kwargs)

    def test_shaders__last_layer(child, multiply, add):
        """
        Applies the test_shaders.last_layer part to `child`. `multiply` and `add` are RGB tuples.
        """

        return Transform(
            child,
            shader="test_shaders.last_layer",
            u_test_shaders_last_layer_multiply=multiply + (1.0,),
            u_test_shaders_last_layer_add=add + (0.0,),
        )

    def test_shaders__last_rotate(child):
        """
        Applies the test_shaders.last_rotate part to `child`.
        """

        return Transform(child, shader="test_shaders.last_rotate")

    def test_shaders__stamp(child, color, size):
        """
        Applies the test_shaders.stamp part to `child`, with a texture of `color` and `size`.
        """

        return Transform(
            child,
            shader="test_shaders.stamp",
            u_test_shaders_stamp_tex=test_shaders__SizedSolid(color, size),
            u_test_shaders_stamp_size=size,
        )

    def test_shaders__make_scenes():
        """
        Returns a map from the name of a scene to the displayable that uses repeatable shader parts in it.
        """

        red = (1.0, 0.0, 0.0)
        yellow = (1.0, 1.0, 0.0)
        magenta = (1.0, 0.0, 1.0)
        black = (0.0, 0.0, 0.0)
        blue = (0.0, 0.0, 1.0)
        white = (1.0, 1.0, 1.0)
        green = (0.0, 1.0, 0.0)

        layer = test_shaders__layer
        last_layer = test_shaders__last_layer
        last_rotate = test_shaders__last_rotate
        solid = Solid("#00f")

        # Changes any color to yellow, and then a color to magenta if it has red in it.
        inner = layer(solid, black, yellow)

        plain = {
            "u_test_shaders_layer_multiply": (0.0, 0.0, 0.0, 1.0),
            "u_test_shaders_layer_add": (0.0, 0.0, 0.0, 0.0),
        }

        return {
            "nested": layer(inner, magenta, blue),
            "nested_mesh": layer(layer(solid, black, yellow, mesh=True), magenta, blue, mesh=True),
            "nested_mesh_uniforms": layer(
                test_shaders__Mesh(
                    solid, "test_shaders.layer",
                    u_test_shaders_layer_multiply=(0.0, 0.0, 0.0, 1.0),
                    u_test_shaders_layer_add=(1.0, 1.0, 0.0, 0.0)),
                magenta, blue),
            "plain_between": layer(Transform(inner, **plain), magenta, blue),
            "plain_inside": layer(layer(Transform(solid, **plain), black, yellow), magenta, blue),
            "default_inner": layer(layer(solid), white, red),
            "default_outer": layer(layer(solid, black, red)),
            "rotate_once": Transform(Solid("#f00"), shader="test_shaders.rotate"),
            "rotate_twice": Transform(
                Transform(Solid("#f00"), shader="test_shaders.rotate"), shader="test_shaders.rotate"),
            "rotate_mesh": test_shaders__Mesh(Solid("#f00"), "test_shaders.rotate"),
            "rotate_mesh_nested": Transform(
                test_shaders__Mesh(Solid("#f00"), "test_shaders.rotate"), shader="test_shaders.rotate"),
            "stamp": test_shaders__stamp(
                test_shaders__stamp(Solid("#000"), "#f00", (64, 32)), "#0f0", (32, 96)),
            "last_nested": last_layer(last_layer(solid, black, yellow), magenta, blue),
            "last_rotate_inside": last_layer(last_rotate(Solid("#f00")), red, black),
            "last_rotate_outside": last_rotate(last_layer(Solid("#f00"), red, black)),
            "last_three": last_layer(last_rotate(last_layer(Solid("#000"), black, green)), yellow, blue),
        }

define test_shaders__scenes = test_shaders__make_scenes()

screen test_shaders__scene(d):
    fixed xysize (256, 192) align (0.5, 0.5):
        add d

label test_shaders__blank:
    scene expression Solid("#336")
    pause

    return

transform test_shaders__both:
    shader [ "test_shaders.modern", "test_shaders.legacy" ]
    u_test_shaders_modern_amount 0.5
    u_test_shaders_legacy_amount 0.5


label test_shaders__render__label:
    show eileen happy at test_shaders__both

    return


# ==============
# === Tests ====
# ==============

testsuite shaders:
    after testcase:
        if not screen "main_menu":
            run MainMenu(confirm=False, save=False)

    testcase builtin_parts:
        description "Ren'Py's own shader parts compile at the emitted version"

        python:
            compiled = 0

            for name in sorted(renpy.gl2.gl2shadercache.shader_part):
                if not name.startswith("renpy."):
                    continue
                if name in ("renpy.geometry", "renpy.ftl"):
                    continue

                error = test_shaders__compile("renpy.texture", name)
                assert error is None, f"{name} did not compile: {error}"
                compiled += 1

            assert compiled > 10, f"Only {compiled} built-in shader parts were found."

    testcase builtin_dialect:
        description "Ren'Py's own shader parts translate down to the oldest dialect"
        # This needs no GL driver, but the renpy.* parts are registered by renpy/common/_shaders.rpym when a
        # game starts, so it can't be a pytest.

        python:
            import renpy.gl2.gl2shadercache as shadercache

            newest = shadercache.DIALECTS[-1]
            oldest = shadercache.DIALECTS[0]
            oldest_name = shadercache.dialect_name(oldest)
            version = shadercache.dialect_version(True, oldest)

            for name, part in sorted(shadercache.shader_part.items()):
                if not name.startswith(("renpy.", "live2d.", "textshader.")):
                    continue

                assert part.glsl == newest, \
                    f"{name} is not written in {shadercache.dialect_name(newest)}."
                assert part.minimum_dialect == oldest, \
                    f"{name} uses {part.minimum_feature}, so it can't run on a {oldest_name} system."

                for fragment in (False, True):
                    if fragment:
                        variables = part.fragment_variables
                        parts = part.fragment_parts
                        functions = part.fragment_functions
                    else:
                        variables = part.vertex_variables
                        parts = part.vertex_parts
                        functions = part.vertex_functions

                    text = shadercache.source(
                        variables,
                        [ (prio, nm, t, part.glsl) for prio, nm, t in parts ],
                        [ (functions, part.glsl) ],
                        fragment, True, version)

                    for _newer, pattern, marker in shadercache.newer_markers(oldest):
                        assert not pattern.search(text), \
                            f"{name} still uses {marker} when emitted as {oldest_name}."

    testcase mixed_dialects:
        description "Parts in both dialects combine into one shader"

        python:
            error = test_shaders__compile(
                "renpy.texture", "test_shaders.modern", "test_shaders.legacy")
            assert error is None, f"Mixed-dialect shader did not compile: {error}"

    testcase es3_features:
        description "GLSL ES 3.00 features work where the system provides them"

        python:
            cache = test_shaders__cache()
            error = test_shaders__compile("renpy.texture", "test_shaders.es3")

            if cache.version >= 300:
                assert error is None, \
                    f"ES 3.00 features did not compile at GLSL {cache.version}: {error}"
            else:
                assert error is not None, \
                    f"ES 3.00 features unexpectedly compiled at GLSL {cache.version}"

    testcase undeclared_legacy_compiles:
        description "A part in legacy syntax that doesn't declare a dialect compiles"
        # That such a part is inferred to be GLSL ES 1.00 is checked in
        # testcases/pytests/test_gl2_gl2shadercache.py; this checks that it works with a real driver.

        python:
            error = test_shaders__compile("renpy.texture", "test_shaders.undeclared")
            assert error is None, f"Legacy part did not compile: {error}"

    testcase helper_function_variables:
        description "A shader-local variable used by both stages' functions is declared once"

        python:
            cache = test_shaders__cache()
            error = test_shaders__compile("renpy.texture", "test_shaders.helper")
            assert error is None, f"Helper-function shader did not compile: {error}"

            baseline = cache.get(("renpy.texture",))
            helper = cache.get(("renpy.texture", "test_shaders.helper"))
            assert len(helper.uniform_setters) == len(baseline.uniform_setters) + 1, \
                "A uniform shared by both stages should have one setter"

    testcase renders:
        description "Draws with parts in both dialects"

        run Start("test_shaders__render__label")
        pause 0.3

    testcase repeatable_compiles:
        description "Repeatable parts compile with several instances"
        # Run this with RENPY_GLSL_VERSION set to check that they compile in each dialect.
        parameter parts = [
            ("layer",),
            ("legacy_layer",),
            ("rotate",),
            ("stamp",),
            ("last_layer",),
            ("last_rotate",),
            ("layer", "legacy_layer", "rotate", "stamp", "last_layer", "last_rotate"),
        ]

        python:
            names = ["test_shaders." + i for i in parts]
            error = test_shaders__compile("renpy.texture", *(names * 3))
            assert error is None, f"Repeatable parts did not compile: {error}"

    testcase repeatable_draws:
        description "Nested transforms each apply a repeatable part, with their own uniforms, innermost first"
        # In the nested scenes, the inner instance changes the color to yellow, and the outer one changes yellow to
        # magenta. Running them in the other order would give yellow. An ordinary uniform set between or inside them
        # would give black if an instance used it. The stamp scene is only yellow if each instance has its own texture,
        # resolution, and virtual size.
        #
        # The last_ scenes run fragment_last text, innermost first, following the nesting of different parts as well as
        # of one part. Running last_nested in the other order would give yellow. In last_rotate_inside, rotating red to
        # blue and then keeping only red gives black, and in last_rotate_outside, keeping red and then rotating it gives
        # blue; each would give the other's color in the wrong order. last_three changes black to green, rotates it to
        # red, and changes red to magenta. Running each part's instances together would give yellow.
        parameter (name, color) = [
            ("nested", "#f0f"),
            ("nested_mesh", "#f0f"),
            ("nested_mesh_uniforms", "#f0f"),
            ("plain_between", "#f0f"),
            ("plain_inside", "#f0f"),
            ("default_inner", "#ff0"),
            ("default_outer", "#0f0"),
            ("rotate_once", "#00f"),
            ("rotate_twice", "#0f0"),
            ("rotate_mesh", "#00f"),
            ("rotate_mesh_nested", "#0f0"),
            ("stamp", "#ff0"),
            ("last_nested", "#f0f"),
            ("last_rotate_inside", "#000"),
            ("last_rotate_outside", "#00f"),
            ("last_three", "#f0f"),
        ]

        run Start("test_shaders__blank")
        pause 0.2

        run Show("test_shaders__scene", d=Solid(color))
        pause 0.2
        $ test_shaders__expected = renpy.exports.screenshot_to_bytes(None)

        run Show("test_shaders__scene", d=test_shaders__scenes[name])
        pause 0.2
        assert eval renpy.exports.screenshot_to_bytes(None) == test_shaders__expected

        run Hide("test_shaders__scene")
        pause 0.2
        assert eval renpy.exports.screenshot_to_bytes(None) != test_shaders__expected
