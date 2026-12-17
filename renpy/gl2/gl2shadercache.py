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

import collections
import copy
import hashlib
import json
import math
import os
import re
import struct
import sys
import tempfile

import renpy

# A map from shader part name to ShaderPart
shader_part = {}

def _get_shader_cache():
    draw = renpy.display.draw

    if draw is None:
        return None

    return getattr(draw, "shader_cache", None)


def predict_shader(partnames, cache=None):
    if not renpy.config.predict_shaders:
        return

    if isinstance(partnames, str):
        partnames = (partnames,)
    else:
        partnames = tuple(partnames)

    if cache is None:
        cache = _get_shader_cache()

    if cache is None:
        return

    cache.predict(partnames)


def has_predicted_shaders(cache=None):
    if cache is None:
        cache = _get_shader_cache()

    if cache is None:
        return False

    if not renpy.config.predict_shaders:
        cache.predicted.clear()

        return False

    return bool(cache.predicted)


def preload_predicted_shader(cache=None):
    if cache is None:
        cache = _get_shader_cache()

    if cache is None:
        return False

    if not renpy.config.predict_shaders:
        cache.predicted.clear()

        return False

    return cache.preload_predicted()


# The name of the variable a fragment shader writes its color to, when the
# modern dialect is being emitted (for legacy support, as GLSL ES 3.00 removed
# gl_FragColor).
FRAGMENT_OUTPUT = "fragment_color"

# The GLSL versions each dialect is emitted as.
DIALECT_VERSIONS = {
    100: (100, 120),
    300: (300, 330),
}

# The GLSL dialects a shader part can be authored in, from oldest to newest.
DIALECTS = tuple(sorted(DIALECT_VERSIONS))

# A map from a GLSL version to the dialect it belongs to. A part can declare
# either spelling.
GLSL_DIALECTS = {version: dialect for dialect, versions in DIALECT_VERSIONS.items() for version in versions}

# The GLSL versions shaders can be emitted in.
GLSL_VERSIONS = tuple(sorted(GLSL_DIALECTS))

# The names below are only rewritten when they stand alone.
STANDALONE = r"(?<![\w.]){}\b"

# Rewrites applied to a shader part authored in the legacy dialect.
LEGACY_TO_MODERN = [
    (re.compile(STANDALONE.format("texture2DProjLodEXT")), "textureProjLod"),
    (re.compile(STANDALONE.format("texture2DLodEXT")), "textureLod"),
    (re.compile(STANDALONE.format("texture2DProjLod")), "textureProjLod"),
    (re.compile(STANDALONE.format("texture2DLod")), "textureLod"),
    (re.compile(STANDALONE.format("texture2DProj")), "textureProj"),
    (re.compile(STANDALONE.format("texture2D")), "texture"),
    (re.compile(STANDALONE.format("textureCubeLod")), "textureLod"),
    (re.compile(STANDALONE.format("textureCube")), "texture"),
    (re.compile(STANDALONE.format("gl_FragColor")), FRAGMENT_OUTPUT),
]

# The reverse. Note that a part that uses a feature the legacy dialect lacks
# will fail to compile with an error and source code.
MODERN_TO_LEGACY = [
    (re.compile(STANDALONE.format(FRAGMENT_OUTPUT)), "gl_FragColor"),
    (re.compile(r"(?<![\w.])textureProjLod\s*\("), "texture2DProjLod("),
    (re.compile(r"(?<![\w.])textureLod\s*\("), "texture2DLod("),
    (re.compile(r"(?<![\w.])textureProj\s*\("), "texture2DProj("),
    (re.compile(r"(?<![\w.])texture\s*\("), "texture2D("),
]

# Legacy fragment shaders can only get LOD sampling through an extension.
LOD_EXTENSION = {
    True: ("GL_EXT_shader_texture_lod", "EXT"),
    False: ("GL_ARB_shader_texture_lod", ""),
}

LOD_FUNCTIONS = re.compile(r"(?<![\w.])(texture2DProjLod|texture2DLod)(?:EXT)?\s*\(")

# GLSL ES 1.00 fragment shaders can only use derivatives through an extension. Desktop GLSL 1.20 has them built in.
DERIVATIVE_EXTENSION = "GL_OES_standard_derivatives"

DERIVATIVE_FUNCTIONS = re.compile(r"(?<![\w.])(dFdx|dFdy|fwidth)\s*\(")

# Uniform operations that take a texture, so the uniforms they're computed from can't have defaults.
TEXTURE_OPERATIONS = {"res", "virtual_size", "to_crop"}

# Separates a local name from the part and depth that identify the instance of a repeatable part it belongs to.
LOCAL_SEPARATOR = "_LOCAL_"

# The priorities of the blocks of a repeatable part that run before and after every block with a numeric priority, one
# instance at a time, in the order the instances are nested.
FIRST = "first"
LAST = "last"


# Strip comments so they can't cause errors in parsing.
GLSL_COMMENTS = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)

# Builtins that only exist in the legacy dialect, used to check for version
# errors.
LEGACY_MARKERS = [
    (re.compile(STANDALONE.format("gl_FragColor")), "gl_FragColor", FRAGMENT_OUTPUT),
    (re.compile(STANDALONE.format("gl_FragData")), "gl_FragData", FRAGMENT_OUTPUT),
    (re.compile(STANDALONE.format("texture2DProjLodEXT")), "texture2DProjLodEXT", "textureProjLod"),
    (re.compile(STANDALONE.format("texture2DLodEXT")), "texture2DLodEXT", "textureLod"),
    (re.compile(STANDALONE.format("texture2DProjLod")), "texture2DProjLod", "textureProjLod"),
    (re.compile(STANDALONE.format("texture2DLod")), "texture2DLod", "textureLod"),
    (re.compile(STANDALONE.format("texture2DProj")), "texture2DProj", "textureProj"),
    (re.compile(STANDALONE.format("texture2D")), "texture2D", "texture"),
    (re.compile(STANDALONE.format("textureCubeLod")), "textureCubeLod", "textureLod"),
    (re.compile(STANDALONE.format("textureCube")), "textureCube", "texture"),
]

# The modern spelling of each legacy storage qualifier.
LEGACY_STORAGE = {
    "attribute": "in",
    "varying": "out",
}

# The constructs each dialect introduced that are only spelled differently in an
# older one.
TRANSLATED_MARKERS = {
    300: [
        (re.compile(STANDALONE.format(FRAGMENT_OUTPUT)), FRAGMENT_OUTPUT),
        (re.compile(STANDALONE.format("textureLod")), "textureLod"),
        (re.compile(STANDALONE.format("textureProjLod")), "textureProjLod"),
        (re.compile(r"(?<![\w.])texture\s*\("), "texture"),
    ],
}

# The constructs each dialect introduced that an older one has no equivalent
# for, which hold a part to the dialect that introduced them.
UNTRANSLATED_MARKERS = {
    300: [
        (re.compile(STANDALONE.format("textureSize")), "textureSize"),
        (re.compile(STANDALONE.format("texelFetch")), "texelFetch"),
        (re.compile(STANDALONE.format("textureGrad")), "textureGrad"),
        (re.compile(STANDALONE.format("switch")), "switch"),
        (re.compile(r"%"), "the % operator"),
        (re.compile(r"<<|>>"), "a bitwise shift"),
        (re.compile(r"(?<!&)&(?!&)|(?<!\|)\|(?!\|)|(?<!\^)\^(?!\^)"), "a bitwise operator"),
    ],
}

# The variable types each dialect introduced.
UNTRANSLATED_TYPES = {
    300: {"int", "ivec2", "ivec3", "ivec4", "bool", "bvec2", "bvec3", "bvec4"},
}

# Varying types that GLSL ES 3.00 and GLSL 3.30 refuse to interpolate.
FLAT_TYPES = UNTRANSLATED_TYPES[300]


def dialect_name(dialect):
    return "GLSL ES {}.{:02d}".format(dialect // 100, dialect % 100)


def newer_markers(dialect):
    for d in DIALECTS:
        if d <= dialect:
            continue

        for pattern, name in TRANSLATED_MARKERS.get(d, []) + UNTRANSLATED_MARKERS.get(d, []):
            yield d, pattern, name


def config_dialect():
    """
    The dialect selected by config.glsl_version, used by shader parts that
    don't declare one of their own.
    """

    version = renpy.config.glsl_version

    if version not in GLSL_DIALECTS:
        raise Exception(
            "config.glsl_version is {!r}, which is not a known GLSL dialect. Use {}.".format(
                version, ", or ".join("{} for {}".format(d, dialect_name(d)) for d in DIALECTS)
            )
        )

    return GLSL_DIALECTS[version]


def parse_glsl_version(s):
    """
    Parses the string returned by glGetString(GL_SHADING_LANGUAGE_VERSION).
    """

    if s is None:
        return None

    m = re.search(r"(\d+)\.(\d+)", s)

    if m is None:
        return None

    return int(m.group(1)) * 100 + int(m.group(2).ljust(2, "0"))


def dialect_version(gles, dialect):
    gles_version, desktop_version = DIALECT_VERSIONS[dialect]

    return gles_version if gles else desktop_version


def emit_version(gles, glsl_version):
    """
    Given the GLSL version the current context reports supporting, returns
    the version Ren'Py will actually emit shaders in.
    """

    if glsl_version is None:
        glsl_version = 0

    rv = dialect_version(gles, DIALECTS[0])

    for dialect in DIALECTS:
        version = dialect_version(gles, dialect)

        if glsl_version >= version:
            rv = version

    return rv


def translate(text, source_version, target_version):
    """
    Translates a chunk of shader source between dialects, if it wasn't authored
    in the one being emitted.

    `source_version`
        The dialect the text was authored in, one of DIALECTS.

    `target_version`
        The GLSL version being emitted, one of GLSL_VERSIONS.
    """

    target_dialect = GLSL_DIALECTS[target_version]

    if source_version == target_dialect:
        return text

    if source_version > target_dialect:
        rules = MODERN_TO_LEGACY
    else:
        rules = LEGACY_TO_MODERN

    for pattern, replacement in rules:
        text = pattern.sub(replacement, text)

    return text


def merge_variables(variables):
    merged = {}

    for v in variables:
        key = (v.storage, v.type, v.name, v.array)
        old = merged.get(key, None)

        merged[key] = v if old is None else old.merge(v)

    return sorted(merged.values(), key=lambda x: (x.name, x.storage, x.type))


def link_variables(vertex_variables, fragment_variables):
    """
    Merges the two stages' variables, unifying the qualifiers of each varying that
    appears in both.
    """

    vertex = merge_variables(vertex_variables)
    fragment = merge_variables(fragment_variables)

    linked = {}

    for v in vertex + fragment:
        if v.storage != "varying":
            continue

        if v.name not in linked:
            linked[v.name] = v
            continue

        old = linked[v.name]

        # None for any name the stages disagree about
        if old is None:
            continue
        elif (old.type, old.array) == (v.type, v.array):
            linked[v.name] = old.merge(v)
        else:
            linked[v.name] = None

    def relink(variables):
        return [ linked.get(v.name) or v if v.storage == "varying" else v for v in variables ]

    return relink(vertex), relink(fragment)


def register_shader(name, **kwargs):
    """
    :doc: register_shader

    This registers a shader part. This takes `name`, and then
    keyword arguments.

    `name`
        A string giving the name of the shader part. Names starting with an
        underscore or "renpy." are reserved for Ren'Py.

    `glsl`
        The GLSL dialect this shader part is written in: 300 for GLSL ES 3.00
        or 100 for GLSL ES 1.00.

        This defaults to None, meaning the part follows
        :var:`config.glsl_version`: 300 for new games and 100 for games that
        declare compatibility with Ren'Py 8.5 or earlier.

        Ren'Py translates between the two dialects as needed, so a ``glsl=300``
        part still runs on a device that only provides GLSL ES 1.00 unless it
        uses a feature not present in the older version.

        A part that doesn't declare a dialect, and would be treated as GLSL ES
        3.00, is checked for constructs that only exist in GLSL ES 1.00 - such
        as ``gl_FragColor``, ``texture2D``, ``attribute``, and ``varying``.
        Finding one is an error, since it means the part was written for the
        older dialect but did not declare as much.

        Layout qualifiers are reserved for declaring additional fragment outputs
        once multiple render targets are supported: location 0 is Ren'Py's
        ``fragment_color``, and outputs declared by a shader part will start at 1.
        A plain ``out`` will continue to mean a value passed from the vertex shader
        to the fragment shader.

    `variables`
        The variables used by the shader part. These should be listed one per
        line, a storage class followed by a type, name, and semicolon.

        With ``glsl=300``, the storage class is ``uniform``, ``in`` for a
        value that comes from the mesh, or ``out`` for a value the vertex
        shader passes to the fragment shader::

            variables='''
            uniform sampler2D tex0;
            in vec2 a_tex_coord;
            out vec2 v_tex_coord;
            '''

        With ``glsl=100``, it is ``uniform``, ``attribute``, or ``varying``::

            variables='''
            uniform sampler2D tex0;
            attribute vec2 a_tex_coord;
            varying vec2 v_tex_coord;
            '''

    `vertex_functions`
        If given, a string containing functions that will be included in the
        vertex shader.

    `fragment_functions`
        If given, a string containing functions that will be included in the
        fragment shader.

    Keyword arguments beginning with ``default_`` give a default value for a
    uniform, which is used when the uniform isn't set by a transform or
    displayable. The rest of the argument name is the name of a uniform
    declared in `variables`, and can use :ref:`shader local variables
    <shader-local-variables>`, so ``default_u__strength`` gives the default
    for ``u__strength``. A uniform declared with an operation, like
    ``u__color__premul``, uses the default for the uniform it's computed from,
    given as ``default_u__color``. If the value is callable, it's called with no
    arguments each time the shader is applied, to get the value of the
    uniform. Textures, and uniforms Ren'Py supplies itself, such as
    ``u_time`` and ``res0``, can't have defaults. If more than one part in a
    shader gives a default for the same uniform, which one is used is
    unspecified. ::

        renpy.register_shader("example.tint", variables='''
            uniform vec4 u__color;
        ''', fragment_300='''
            fragment_color *= u__color;
        ''', default_u__color=(1.0, 0.5, 0.5, 1.0))

    `local`
        If not None, this makes the shader part :ref:`repeatable
        <repeatable-shader-parts>`, so that when nested transforms list it, it
        runs once for each of them. This should be a list of the uniforms that
        have a separate value for each transform, and can be empty. It can
        also contain the names of varyings, GLSL variables, and functions that
        the shader part uses. Names that begin with ``v__`` and ``l__`` are
        always separate, and don't need to be listed.

    Other keyword arguments should start with ``vertex_`` or ``fragment_``,
    and end with an integer priority. So "fragment_200" or "vertex_300". These
    give text that's placed in the appropriate shader at the given priority,
    with lower priority numbers inserted before higher priority numbers.

    A repeatable shader part can also be given ``vertex_first``,
    ``vertex_last``, ``fragment_first``, and ``fragment_last``. These give text
    that's placed before or after all of the text with a priority, as
    described in :ref:`repeatable-shader-parts`. They run in opposite orders:
    the ``_first`` text runs from the outermost transform to the innermost, and
    the ``_last`` text runs from the innermost transform to the outermost.
    """

    return ShaderPart(name, **kwargs)


def number_instances(partnames):
    """
    Yields a (name, depth) pair for each name in `partnames`. The depth counts the times the name was seen before, so
    the copies of a repeatable part that nested Renders list are numbered from 0, the outermost.
    """

    counts = collections.Counter()

    for i in partnames:
        yield i, counts[i]
        counts[i] += 1


def limit_instances(partnames, saved):
    """
    Returns `partnames`, a tuple produced by passing `saved` through config.shader_part_filter, with the copies of each
    repeatable part limited to the number in `saved`, or to one if it isn't there.

    The names saved in shaders.txt have already been filtered. Without this, a filter that adds a repeatable part would
    add another instance of it each time the game starts. For the same reason, a filter that reorders the instances of
    ordered parts has that undone, so they keep the order in `saved`.
    """

    rv = []

    for name, depth in number_instances(partnames):
        part = shader_part.get(name, None)

        if (part is not None) and part.repeatable and depth >= max(saved.count(name), 1):
            continue

        rv.append(name)

    return restore_order(tuple(rv), saved)


def is_ordered(name):
    """
    Returns true if `name` is a repeatable shader part with _first or _last text, whose instances are kept in nesting
    order in the name of a shader.
    """

    part = shader_part.get(name, None)

    return (part is not None) and part.ordered


def restore_order(partnames, saved):
    """
    Returns `partnames` with the instances of ordered parts in the order they have in `saved`, provided the two list
    the same instances of them once names beginning with "-" are applied. Otherwise, returns `partnames` unchanged.
    """

    def surviving(names):
        removed = {i[1:] for i in names if i.startswith("-")}
        return lambda name: is_ordered(name) and name not in removed

    kept = surviving(partnames)
    saved_kept = surviving(saved)

    ordered = [i for i in partnames if kept(i)]
    saved_ordered = [i for i in saved if saved_kept(i)]

    if (ordered == saved_ordered) or (collections.Counter(ordered) != collections.Counter(saved_ordered)):
        return partnames

    replacements = iter(saved_ordered)

    return tuple(next(replacements) if kept(i) else i for i in partnames)


def localize_uniforms(uniforms, parent_shaders, shaders):
    """
    Returns the uniforms to merge into the drawing context for a Render or Model, with the uniforms that are local to
    the repeatable parts it lists renamed to belong to the instances it creates.

    `uniforms`
        The dict of uniforms the Render or Model sets. This isn't modified, but is returned when nothing is renamed.

    `parent_shaders`
        A tuple of the names of the shader parts listed by the Renders that contain it.

    `shaders`
        A tuple of the names of the shader parts it lists, or None.
    """

    if not uniforms or not shaders:
        return uniforms

    parts = [shader_part[i] for i in dict.fromkeys(shaders) if i in shader_part]
    local_parts = [(i, parent_shaders.count(i.name)) for i in parts if i.local_uniforms]

    if not local_parts:
        return uniforms

    rv = {}

    for k, v in uniforms.items():
        base = k.rpartition("_OP_")[0] or k
        instances = [(part, depth) for part, depth in local_parts if base in part.local_uniforms]

        for part, depth in instances:
            rv[part.instance_name(k, depth)] = v

        # When this is local to one of the parts, the others may still share it.
        if not instances or any(base in i.shared_uniforms for i in parts):
            rv[k] = v

    return rv


def get_uniform_defaults(partnames):
    """
    Returns a dict mapping uniform names to the defaults given by the shader parts named in `partnames` with
    default_ keyword arguments. When more than one part gives a default for a uniform, the first part's is used.
    Each instance of a repeatable part has its own copy of the defaults for its local uniforms. Unknown part names are
    skipped.
    """

    rv = {}

    for i, depth in number_instances(partnames):
        p = shader_part.get(i, None)

        if p is None:
            continue

        for k, v in p.uniform_defaults.items():
            if k in p.local_uniforms:
                k = p.instance_name(k, depth)

            rv.setdefault(k, v)

    return rv


class ShaderPart(object):
    """
    Arguments are as for register_shader.

    """

    def __init__(
        self,
        name,
        variables="",
        vertex_functions="",
        fragment_functions="",
        private_uniforms=False,
        glsl=None,
        local=None,
        **kwargs,
    ):
        if not re.match(r"^[\w\.]+$", name):
            raise Exception(
                "The shader name {!r} contains an invalid character. Shader names are limited to ASCII alphanumeric characters, _, and .".format(
                    name
                )
            )

        if (glsl is not None) and (glsl not in GLSL_DIALECTS):
            options = ", or ".join(
                "glsl={} (or the equivalent glsl={}) for {}".format(gles, desktop, dialect_name(d))
                for d, (gles, desktop) in sorted(DIALECT_VERSIONS.items())
            )

            raise Exception("In shader {}: glsl={!r} is not a known GLSL dialect. Use {}.".format(name, glsl, options))

        # This is checked before the part is registered, so that it doesn't replace a valid part with the same name.
        for k in kwargs:
            if (local is None) and k in ("vertex_" + FIRST, "vertex_" + LAST, "fragment_" + FIRST, "fragment_" + LAST):
                raise Exception(f"In shader {name}: {k} can only be given to a shader part that is given local.")

        self.name = name
        shader_part[name] = self

        self.declared_glsl = GLSL_DIALECTS[glsl] if (glsl is not None) else None

        # True once this part has been checked for legacy constructs.
        self.checked_glsl = False

        # The dialect inferred for a part that doesn't declare one, but uses
        # constructs that only exist in the oldest dialect.
        self.inferred_glsl = None

        # The oldest dialect this part can be emitted in and the construct that
        # requires it.
        self.found_dialect = None
        self.found_feature = None

        # The legacy storage qualifier this part declared a variable with, if
        # any.
        self.legacy_storage = None

        self.vertex_functions = self.substitute_name(vertex_functions)
        self.fragment_functions = self.substitute_name(fragment_functions)

        # A list of priority, text pairs for each section of the vertex and fragment shaders.
        self.vertex_parts = []
        self.fragment_parts = []

        # Sets of (storage, type, name) tuples, where storage is one of 'uniform', 'attribute', or 'varying',
        self.vertex_variables = set()
        self.fragment_variables = set()

        # A map from variable name to type.
        self.variable_types = {}

        # The names of the attributes this part declares.
        self.attributes = set()

        # A sets of variable names used in the vertex and fragments shader.
        vertex_used = set()
        fragment_used = set()

        for m in re.finditer(r"\b\w+\b", self.vertex_functions):
            vertex_used.add(m.group(0))

        for m in re.finditer(r"\b\w+\b", self.fragment_functions):
            fragment_used.add(m.group(0))

        self.uniforms = []

        # The chunks of GLSL this part supplies, before names are expanded.
        raw_sources = [variables, vertex_functions, fragment_functions]

        # A map from the expanded name of a uniform to its default value, or a callable that returns it.
        self.uniform_defaults = {}

        for k, v in kwargs.items():
            if k.startswith("default_"):
                self.uniform_defaults[self.expand_name(k[len("default_") :])] = v
                continue

            shader, _, priority = k.partition("_")

            raw_sources.append(v)
            v = self.substitute_name(v)

            if not priority:
                # Trigger error handling.
                shader = None

            if priority not in (FIRST, LAST):
                try:
                    priority = int(priority)
                except Exception:
                    shader = None

            if shader == "vertex":
                parts = self.vertex_parts
                used = vertex_used
            elif shader == "fragment":
                parts = self.fragment_parts
                used = fragment_used
            else:
                raise Exception(
                    "Keyword arguments to ShaderPart must be of the form {vertex,fragment}_{priority}, "
                    "{vertex,fragment}_{first,last}, or default_{uniform}."
                )

            parts.append((priority, name, v))

            for m in re.finditer(r"\b\w+\b", v):
                used.add(m.group(0))

        variables = self.substitute_name(variables)

        for l in variables.split("\n"):
            l = l.partition("//")[0]
            l = l.strip()
            if not l:
                continue

            if self.legacy_storage is None:
                m = re.search(r"\b(attribute|varying)\b", l)

                if m is not None:
                    self.legacy_storage = m.group(1)

            v = renpy.gl2.gl2shader.Variable(self.name, l)

            if v.storage not in {"uniform", "attribute", "varying"}:
                raise Exception(
                    "In shader {}: Unknown shader variable line {!r}. Only the form '{{uniform,in,out}} {{type}} {{name}};' is allowed, or the equivalent '{{uniform,attribute,varying}} {{type}} {{name}};'.".format(
                        self.name, l
                    )
                )

            if v.array:
                self.variable_types[v.name] = v.type + "[]"
            else:
                self.variable_types[v.name] = v.type

            if v.storage == "attribute":
                self.attributes.add(v.name)

            if v.name in vertex_used:
                self.vertex_variables.add(v)

            if v.name in fragment_used:
                self.fragment_variables.add(v)

            if v.storage == "uniform" and not private_uniforms:
                renpy.display.transform.add_uniform(v.name, v.type)

            if v.storage == "uniform":
                self.uniforms.append(v.name)

        # Uniforms declared without an operation, and a map from the base name of a uniform declared with an
        # operation, like u_color_OP_premul, to its operations. A uniform with an operation takes the default for
        # its base name.
        plain_uniforms = set()
        uniform_operations = {}

        for u in self.uniforms:
            if "_OP_" in u:
                base, _, operation = u.rpartition("_OP_")
                uniform_operations.setdefault(base, set()).add(operation)
            else:
                plain_uniforms.add(u)

        from renpy.gl2.gl2uniform import UNIFORM_GETTER_CLASSES

        for k in self.uniform_defaults:
            if k in UNIFORM_GETTER_CLASSES:
                raise Exception(
                    f"In shader {self.name}: default_{k} is given, but {k} is supplied by Ren'Py, so it can't have a "
                    "default."
                )

            if (k not in plain_uniforms) and (k not in uniform_operations):
                raise Exception(f"In shader {self.name}: default_{k} is given, but {k} is not a uniform.")

            if self.variable_types.get(k, "").startswith("sampler") or (
                uniform_operations.get(k, set()) & TEXTURE_OPERATIONS
            ):
                raise Exception(
                    f"In shader {self.name}: default_{k} is given, but {k} is a texture, which can't have a default."
                )

        self.raw_variables = variables

        # True if this part runs once for each nested Render that lists it, rather than once per model.
        self.repeatable = local is not None

        # True if this part has _first or _last text, so the order of its instances in the name of a shader matters.
        self.ordered = any(i[0] in (FIRST, LAST) for i in self.vertex_parts + self.fragment_parts)

        # The sorted expanded names of the things each instance of a repeatable part has its own copy of.
        self.local_names = []

        # The names of the uniforms that are, and aren't, local to each instance, without operations.
        self.local_uniforms = frozenset()
        self.shared_uniforms = frozenset(plain_uniforms | uniform_operations.keys())

        # A regular expression that matches the names in local_names, or None if there are none.
        self.local_regex = None

        if self.repeatable:
            self.set_local(local, raw_sources)

        # The defaults aren't part of the cache data, as they don't change the GLSL.
        cache_data = (
            self.name,
            self.declared_glsl,
            self.raw_variables,
            self.vertex_functions,
            self.fragment_functions,
            self.vertex_parts,
            self.fragment_parts,
        )

        # This is only added for repeatable parts, so the cached programs of other parts remain valid.
        if self.repeatable:
            cache_data += (self.local_names,)

        self.cache_digest = hashlib.sha256(
            json.dumps(cache_data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ).digest()

    def set_local(self, local, raw_sources):
        """
        Sets the names that each instance of this repeatable part has its own copy of.

        `local`
            The list of names given to register_shader.

        `raw_sources`
            The chunks of GLSL this part supplies, before names are expanded, which are searched for v__ and l__ names.
        """

        from renpy.gl2.gl2uniform import UNIFORM_GETTER_CLASSES

        # These separate parts of an instance's name.
        if re.search(r"(?:^|[._])(?:OP|DOT)(?:[._]|$)", self.name):
            raise Exception(
                f"In shader {self.name}: A shader part that is given local can't have OP or DOT as a word in its name."
            )

        if not isinstance(local, (list, tuple, set, frozenset)):
            raise TypeError(f"In shader {self.name}: local must be a list of names, not {local!r}.")

        text = self.raw_variables + "\n" + self.part_source()
        names = set()

        for i in local:
            if not isinstance(i, str) or not re.fullmatch(r"[A-Za-z_]\w*", i, re.ASCII):
                raise Exception(f"In shader {self.name}: local contains {i!r}, which is not a name.")

            name = self.expand_name(i)

            if "_OP_" in self.substitute_name(i) + "_":
                raise Exception(
                    f"In shader {self.name}: local contains {i}, which has an operation. Give the name of the uniform "
                    "it's computed from instead."
                )

            if name in self.attributes or name.startswith("a_"):
                raise Exception(f"In shader {self.name}: local contains {i}, but attributes can't be local.")

            if name in UNIFORM_GETTER_CLASSES or name.startswith("gl_") or name == FRAGMENT_OUTPUT:
                raise Exception(f"In shader {self.name}: local contains {i}, which is supplied by Ren'Py or GLSL.")

            if name.startswith("u_") and name not in self.shared_uniforms:
                raise Exception(f"In shader {self.name}: local contains {i}, which is not a uniform.")

            if not self.uses_local(self.compile_local_regex([name]), text):
                raise Exception(f"In shader {self.name}: local contains {i}, which the shader part doesn't use.")

            names.add(name)

        for source in raw_sources:
            names.update(self.expand_name(i) for i in re.findall(r"\b[vl]__\w+", GLSL_COMMENTS.sub(" ", source)))

        self.local_names = sorted(names - self.attributes)
        self.local_uniforms = self.shared_uniforms.intersection(self.local_names)
        self.shared_uniforms -= self.local_uniforms

        if self.local_names:
            self.local_regex = self.compile_local_regex(self.local_names)

    def compile_local_regex(self, names):
        """
        Returns a regular expression in which group 1 matches any of `names` as a whole word, with or without an
        operation. It also matches comments, swizzles, and fields, without group 1, so that names aren't found in them.
        """

        comment = GLSL_COMMENTS.pattern
        field = rf"\.(?:\s|{comment})*\w+"
        name = r"(?<!\w)({})(?=_OP_|\b)".format("|".join(names))

        return re.compile(f"{comment}|{field}|{name}", re.S)

    def uses_local(self, regex, text):
        """
        Returns true if `text` uses a name matched by `regex`, from compile_local_regex, outside of a comment.
        """

        return any(m.group(1) for m in regex.finditer(text))

    def instance_name(self, name, depth):
        """
        Returns the name that the local name `name` has in the instance of this part at `depth`. If it has an
        operation, that remains at the end.
        """

        base, separator, operation = name.rpartition("_OP_")

        if not separator:
            base = name
            operation = ""

        return f"{base}{LOCAL_SEPARATOR}{self.name.replace('.', '_DOT_')}_{depth}{separator}{operation}"

    def instantiate(self, depth):
        """
        Returns a (variables, parts, functions) tuple for the vertex shader, and another for the fragment shader, with
        the local names replaced by the ones used by the instance at `depth`.

        Functions that don't use a local name are the same in every instance, and GLSL only allows them to be defined
        once, so they're only included in the instance at depth 0.
        """

        vertex = (self.vertex_variables, self.vertex_parts, self.vertex_functions)
        fragment = (self.fragment_variables, self.fragment_parts, self.fragment_functions)

        if not self.repeatable:
            return vertex, fragment

        def localize(s):
            if self.local_regex is None:
                return s

            return self.local_regex.sub(lambda m: self.instance_name(m[1], depth) if m[1] else m[0], s)

        def localize_variable(v):
            name = localize(v.name)

            if name == v.name:
                return v

            v = copy.copy(v)
            v.name = name

            return v

        def localize_stage(variables, parts, functions):
            if depth and (self.local_regex is None or not self.uses_local(self.local_regex, functions)):
                functions = ""

            return (
                [localize_variable(i) for i in variables],
                [(priority, name, localize(text)) for priority, name, text in parts],
                localize(functions),
            )

        return localize_stage(*vertex), localize_stage(*fragment)

    @property
    def glsl(self):
        """
        The dialect this part is written in, one of DIALECTS.

        A part that didn't declare one follows config.glsl_version, unless it uses a construct that only exists
        in the oldest dialect, in which case it's treated as being written in that dialect.
        """

        if self.declared_glsl is not None:
            return self.declared_glsl

        rv = config_dialect()

        if not self.checked_glsl:
            if rv > DIALECTS[0]:
                found = self.find_legacy_syntax()

                if found is not None:
                    legacy, modern = found
                    oldest = DIALECTS[0]

                    renpy.display.log.write(
                        "Shader part %s uses %s, which only exists in %s, and doesn't declare a dialect. "
                        "Treating it as %s. Pass glsl=%d to renpy.register_shader, or rewrite it for %s "
                        "(%s becomes %s) and pass glsl=%d.",
                        self.name,
                        legacy,
                        dialect_name(oldest),
                        dialect_name(oldest),
                        oldest,
                        dialect_name(rv),
                        legacy,
                        modern,
                        rv,
                    )

                    self.inferred_glsl = oldest
            else:
                # A part that says nothing is checked against the dialect it's been given.
                self.check_modern_syntax(rv)

            self.checked_glsl = True

        if self.inferred_glsl is not None:
            return self.inferred_glsl

        return rv

    @property
    def minimum_dialect(self):
        if self.found_dialect is None:
            self.find_minimum_dialect()

        return self.found_dialect

    @property
    def minimum_feature(self):
        if self.found_dialect is None:
            self.find_minimum_dialect()

        return self.found_feature

    def find_minimum_dialect(self):
        text = self.part_source()

        found = DIALECTS[0]
        feature = None

        for dialect in DIALECTS:
            if dialect <= found:
                continue

            name = next((n for pattern, n in UNTRANSLATED_MARKERS.get(dialect, []) if pattern.search(text)), None)

            if name is None:
                name = self.untranslated_interpolation(dialect)

            if name is None:
                name = self.untranslated_type(dialect)

            if name is not None:
                found = dialect
                feature = name

        self.found_dialect = found
        self.found_feature = feature

    def untranslated_type(self, dialect):
        types = UNTRANSLATED_TYPES.get(dialect, ())

        for v in self.vertex_variables | self.fragment_variables:
            if (v.storage != "uniform") and (v.type in types):
                return "{} {}".format(v.type, v.name)

        return None

    def untranslated_interpolation(self, dialect):
        if dialect < 300:
            return None

        for v in self.vertex_variables | self.fragment_variables:
            interpolation = getattr(v, "interpolation", None)

            if interpolation in {"flat", "noperspective"}:
                return f"{interpolation} interpolation on {v.name}"

        return None

    def part_source(self):
        """
        Every chunk of GLSL this part supplies, with comments stripped.
        """

        sources = [self.vertex_functions, self.fragment_functions]
        sources.extend(i[2] for i in self.vertex_parts)
        sources.extend(i[2] for i in self.fragment_parts)

        return GLSL_COMMENTS.sub(" ", "\n".join(i for i in sources if i))

    def check_modern_syntax(self, dialect):
        """
        Raises if this part uses a construct from a dialect newer than
        `dialect`, the one it's being treated as being written in.
        """

        # A part that also uses the legacy dialect is legacy
        if self.legacy_storage is not None:
            return

        text = self.part_source()

        for pattern, _legacy, _modern in LEGACY_MARKERS:
            if pattern.search(text):
                return

        for newer, pattern, name in newer_markers(dialect):
            if pattern.search(text):
                raise Exception(
                    f"Shader part {self.name} uses {name}, which needs {dialect_name(newer)}, but doesn't "
                    f"declare a dialect. Pass glsl={newer} to renpy.register_shader or rewrite it for "
                    f"{dialect_name(dialect)}."
                )

    def find_legacy_syntax(self):
        """
        Returns a (legacy, modern) pair naming a construct this part uses that only exists in the oldest dialect
        and its modern spelling, or None if there isn't one.
        """

        if self.legacy_storage is not None:
            return (self.legacy_storage, LEGACY_STORAGE[self.legacy_storage])

        text = self.part_source()

        for pattern, legacy, modern in LEGACY_MARKERS:
            if pattern.search(text):
                return (legacy, modern)

        return None

    def expand_name(self, s):
        """
        Expands names starting with u__, a__, and v__ to include the shader part name.
        """

        name = self.name.replace(".", "_")

        if s.startswith("u__"):
            return "u_" + name + "_" + s[3:]
        elif s.startswith("a__"):
            return "a_" + name + "_" + s[3:]
        elif s.startswith("v__"):
            return "v_" + name + "_" + s[3:]
        elif s.startswith("l__"):
            return "l_" + name + "_" + s[3:]
        else:
            return s

    def expand_match(self, m):
        """
        Expands a match object using expand_name.
        """

        return self.expand_name(m.group(0))

    def expand_operation(self, m):
        """
        Expands an operation match object using expand_name.
        """

        return "u_{}_OP_{}".format(m.group(1), m.group(2))

    def substitute_name(self, s):
        rv = re.sub(r"\b[uavl]__\w+", self.expand_match, s)
        rv = re.sub(r"\bu_(\w+)__(\w+)", self.expand_operation, rv)
        rv = re.sub(r"\b(tex\d+)__(\w+)", r"\1_OP_\2", rv)
        return rv


# A map from a tuple giving the parts that comprise a shader, to the Shader
# object. The same shader might appear multiple times, to optimize performance.
cache = {}


def source(variables, parts, functions, fragment, gles, version):
    """
    Given lists of variables and parts, converts them into textual source
    code for a shader.

    `fragment`
        Should be set to true to generate the code for a fragment shader.

    `gles`
        True if this is an OpenGL ES context.

    `version`
        The GLSL version to emit, one of 100, 120, 300, or 330.
    """

    rv = []

    # The es suffix is what distinguishes GLSL ES from desktop GLSL, and it's
    # required from GLSL ES 3.00 on.
    if gles and version >= 300:
        rv.append("#version {} es\n".format(version))
    else:
        rv.append("#version {}\n".format(version))

    # Fragment shaders below GLSL ES 3.00 have to declare a default precision.
    if fragment and gles:
        if version >= 300:
            rv.append("""\
precision highp float;
precision highp int;
""")
        else:
            rv.append("""\
#ifdef GL_FRAGMENT_PRECISION_HIGH
    precision highp float;
    precision highp int;
#else
    precision mediump float;
    precision mediump int;
#endif
""")

    # gl_FragColor does not exist in the modern dialect.
    if fragment and version >= 300:
        rv.append("layout(location = 0) out vec4 {};\n".format(FRAGMENT_OUTPUT))

    for v in merge_variables(variables):
        rv.append(v.declaration(fragment, gles, version) + ";\n")

    body = []

    for text, glsl in functions:
        body.append(translate(text, glsl, version))

    body.append("\nvoid main() {\n")

    parts.sort()

    for *_, part, glsl in parts:
        body.append(translate(part, glsl, version))

    body.append("}\n")

    body = "".join(body)

    if fragment and version < 300:
        extension, suffix = LOD_EXTENSION[gles]
        body, count = LOD_FUNCTIONS.subn(r"\g<1>{}(".format(suffix), body)

        if count:
            rv.insert(1, "#extension {} : require\n".format(extension))

        if gles and DERIVATIVE_FUNCTIONS.search(body):
            rv.insert(1, f"#extension {DERIVATIVE_EXTENSION} : require\n")

    rv.append(body)

    return "".join(rv)


shader_part_filter_cache = {}

# File version changes when the record layout changes. Recipe version changes
# whenever shader source generation changes in a way that can make an
# old program binary incompatible with the current engine.
PROGRAM_CACHE_MAGIC = b"renpy shader programs\x00\x00"
PROGRAM_CACHE_RECIPE = b"renpy shader recipe\x00\x00"
PROGRAM_CACHE_RECORD = "<32s32sIIIII"
PROGRAM_CACHE_RECORD_SIZE = struct.calcsize(PROGRAM_CACHE_RECORD)
MAX_PROGRAM_BINARY_SIZE = 16 * 1024 * 1024
MAX_PROGRAM_SOURCE_SIZE = 4 * 1024 * 1024
MAX_PROGRAM_VARIABLES_SIZE = 1024 * 1024
MAX_PROGRAM_CACHE_SIZE = 256 * 1024 * 1024


def shader_program_key(partnames, version):
    rv = hashlib.sha256(struct.pack("<I", version))
    rv.update("\x00".join(partnames).encode("utf-8"))
    return rv.digest()


def shader_recipe_digest(partnames, gles, version):
    rv = hashlib.sha256(PROGRAM_CACHE_RECIPE)
    rv.update(struct.pack("<BII", bool(gles), version, config_dialect()))

    for name in partnames:
        part = shader_part.get(name, None)

        if part is None:
            raise Exception("{!r} is not a known shader part.".format(name))

        name_bytes = name.encode("utf-8")
        rv.update(struct.pack("<I", len(name_bytes)))
        rv.update(name_bytes)
        rv.update(part.cache_digest)

    return rv.digest()


def program_cache_entry_size(key, entry):
    return sys.getsizeof(key) + sys.getsizeof(entry) + sum(sys.getsizeof(value) for value in entry)


def decode_program_variable_specs(data):
    specs = json.loads(data.decode("utf-8"))

    if not isinstance(specs, list):
        raise ValueError("Shader variable metadata is not a list.")

    rv = []

    for spec in specs:
        if not isinstance(spec, list) or len(spec) != 5:
            raise ValueError("Shader variable metadata has an invalid entry.")

        storage, variable_type, name, array, fragment = spec

        if storage not in ("uniform", "attribute"):
            raise ValueError("Shader variable metadata has an invalid storage class.")

        if not isinstance(variable_type, str) or not isinstance(name, str):
            raise ValueError("Shader variable metadata has an invalid type or name.")

        if array is not None and (not isinstance(array, int) or isinstance(array, bool) or array < 1):
            raise ValueError("Shader variable metadata has an invalid array size.")

        if not isinstance(fragment, bool):
            raise ValueError("Shader variable metadata has an invalid stage.")

        rv.append((storage, variable_type, name, array, fragment))

    return tuple(rv)


class ShaderCache(object):
    """
    This class caches shaders that were compiled. It's also responsible for
    recording shaders that have been used, persisting them to disk, and then
    loading the shaders back into the cache.
    """

    def __init__(self, filename, gles, glsl_version=None, driver=None, binary_supported=False):
        # The filename that we'll load the list of shaders from, and
        # persist it to.
        self.filename = filename

        # Are we gles?
        self.gles = gles

        # The GLSL version the context reports supporting, or None if it
        # couldn't be determined.
        self.glsl_version = glsl_version

        # The version shaders are emitted in. This may be lowered later, if a
        # shader turns out not to compile at the version we picked.
        forced = os.environ.get("RENPY_GLSL_VERSION", None)

        if forced is not None:
            if forced.strip() not in [str(i) for i in GLSL_VERSIONS]:
                raise Exception(
                    "RENPY_GLSL_VERSION is {!r}, which is not one of {}.".format(
                        forced, ", ".join(str(i) for i in GLSL_VERSIONS)
                    )
                )

            self.version = dialect_version(gles, GLSL_DIALECTS[int(forced)])

            self.pinned = True
        else:
            self.version = emit_version(gles, glsl_version)

            self.pinned = False

        # Part names that have been reported as being downgraded out of the
        # modern dialect, so that it's only reported once per part.
        self.downgraded = set()

        # A map from tuples of partnames to the shaders that have been
        # created.
        self.cache = {}

        # A set of tuples of partnames corresponding to shaders that existed
        # in the past, but do not exist now.
        self.missing = set()

        # True if this is dirty, and should be saved to the cache.
        self.dirty = False

        self.program_cache_filename = None
        self.program_cache = {}
        self.program_cache_loaded = False
        self.program_cache_dirty = False
        self.program_binary_supported = binary_supported and renpy.config.gl_program_cache
        self.program_cache_size = 0

        if self.program_binary_supported and driver is not None and renpy.config.savedir is not None:
            identity = [str(int(gles))]
            identity.extend(str(i) for i in driver)
            driver_digest = hashlib.sha256("\x00".join(identity).encode("utf-8")).hexdigest()
            cache_directory = os.environ.get("RENPY_GL_PROGRAM_CACHE_DIR", renpy.config.savedir.rstrip("/\\") + "-cache")
            self.program_cache_filename = os.path.join(cache_directory, "shaders-{}.rpyb".format(driver_digest))

        if self.program_cache_filename is None or os.environ.get("RENPY_GL_PROGRAM_CACHE") == "0":
            self.program_binary_supported = False

        # Shader combinations waiting to be compiled in prediction order.
        self.predicted = collections.OrderedDict()

    def load_program_cache(self):
        if self.program_cache_loaded:
            return

        self.program_cache_loaded = True

        if not self.program_binary_supported:
            return

        try:
            program_cache = {}
            memory_size = 0

            with open(self.program_cache_filename, "rb") as f:
                if os.fstat(f.fileno()).st_size > MAX_PROGRAM_CACHE_SIZE:
                    return

                if f.read(len(PROGRAM_CACHE_MAGIC)) != PROGRAM_CACHE_MAGIC:
                    return

                file_size = len(PROGRAM_CACHE_MAGIC)

                while True:
                    header = f.read(PROGRAM_CACHE_RECORD_SIZE)

                    if not header:
                        break

                    key, recipe_digest, binary_format, binary_length, vertex_length, fragment_length, variables_length = struct.unpack(PROGRAM_CACHE_RECORD, header)

                    if not 0 < binary_length <= MAX_PROGRAM_BINARY_SIZE:
                        return

                    if vertex_length > MAX_PROGRAM_SOURCE_SIZE or fragment_length > MAX_PROGRAM_SOURCE_SIZE:
                        return

                    if variables_length > MAX_PROGRAM_VARIABLES_SIZE:
                        return

                    lengths = (binary_length, vertex_length, fragment_length, variables_length)
                    file_size += PROGRAM_CACHE_RECORD_SIZE + sum(lengths)

                    if file_size > MAX_PROGRAM_CACHE_SIZE:
                        return

                    payloads = tuple(f.read(length) for length in lengths)

                    if any(len(data) != length for data, length in zip(payloads, lengths)):
                        return

                    if key in program_cache:
                        return

                    entry = (recipe_digest, binary_format) + payloads
                    entry_size = program_cache_entry_size(key, entry)
                    program_cache[key] = entry

                    if memory_size + entry_size + sys.getsizeof(program_cache) > MAX_PROGRAM_CACHE_SIZE:
                        del program_cache[key]
                    else:
                        memory_size += entry_size

            self.program_cache = program_cache
            self.program_cache_size = memory_size
        except (OSError, ValueError, struct.error):
            return

    def discard_program_binary(self, key):
        entry = self.program_cache.pop(key, None)

        if entry is not None:
            self.program_cache_size -= program_cache_entry_size(key, entry)
            self.program_cache_dirty = True

            if not self.program_cache:
                self.program_cache = {}

    def get_program_binary(self, partnames, version, recipe_digest):
        self.load_program_cache()

        key = shader_program_key(partnames, version)
        entry = self.program_cache.get(key, None)

        if entry is None:
            return None

        cached_digest, binary_format, binary, vertex, fragment, variables = entry

        if cached_digest != recipe_digest:
            self.discard_program_binary(key)

            return None

        try:
            return (binary_format, binary), vertex.decode("utf-8"), fragment.decode("utf-8"), decode_program_variable_specs(variables)
        except (UnicodeError, ValueError, RecursionError):
            self.discard_program_binary(key)

            return None

    def store_program_binary(self, partnames, version, recipe_digest, program):
        if not self.program_binary_supported:
            return

        try:
            binary = program.get_binary()

            if binary is None:
                return

            binary_format, binary_data = binary
            vertex = program.vertex.encode("utf-8")
            fragment = program.fragment.encode("utf-8")
            variables = json.dumps(program.variable_specs, separators=(",", ":")).encode("utf-8")

            if not 0 < len(binary_data) <= MAX_PROGRAM_BINARY_SIZE:
                return

            if len(vertex) > MAX_PROGRAM_SOURCE_SIZE or len(fragment) > MAX_PROGRAM_SOURCE_SIZE:
                return

            if len(variables) > MAX_PROGRAM_VARIABLES_SIZE:
                return

            key = shader_program_key(partnames, version)
            entry = (recipe_digest, binary_format, binary_data, vertex, fragment, variables)
            entry_size = program_cache_entry_size(key, entry)

            if entry_size + sys.getsizeof({key: entry}) > MAX_PROGRAM_CACHE_SIZE:
                return

            self.discard_program_binary(key)
            self.program_cache[key] = entry
            self.program_cache_size += entry_size

            while self.program_cache_size + sys.getsizeof(self.program_cache) > MAX_PROGRAM_CACHE_SIZE:
                self.discard_program_binary(next(iter(self.program_cache)))

            self.program_cache_dirty = True
        except Exception:
            renpy.display.log.write("Could not cache shader program %r.", partnames)
            renpy.display.log.exception()

    def save_program_cache(self):
        if not self.program_cache_dirty or not self.program_binary_supported:
            return

        tmp = None

        try:
            directory = os.path.dirname(self.program_cache_filename)
            os.makedirs(directory, exist_ok=True)

            with tempfile.NamedTemporaryFile(mode="wb", dir=directory, prefix="shaders-", suffix=".tmp", delete=False) as f:
                tmp = f.name
                f.write(PROGRAM_CACHE_MAGIC)

                for key, entry in self.program_cache.items():
                    recipe_digest, binary_format, binary, vertex, fragment, variables = entry

                    f.write(struct.pack(
                        PROGRAM_CACHE_RECORD,
                        key,
                        recipe_digest,
                        binary_format,
                        len(binary),
                        len(vertex),
                        len(fragment),
                        len(variables),
                    ))

                    f.write(binary)
                    f.write(vertex)
                    f.write(fragment)
                    f.write(variables)

            os.replace(tmp, self.program_cache_filename)
            tmp = None

            self.program_cache_dirty = False
        except Exception:
            renpy.display.log.write("Saving shader program cache to {!r}:".format(self.program_cache_filename))
            renpy.display.log.exception()
        finally:
            if tmp is not None:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    def _filter_partnames(self, partnames):
        if renpy.config.shader_part_filter is None:
            return partnames

        new_partnames = shader_part_filter_cache.get(partnames, None)

        if new_partnames is None:
            new_partnames = renpy.config.shader_part_filter(partnames)
            shader_part_filter_cache[partnames] = new_partnames

        return new_partnames

    def _normalize_partnames(self, partnames):
        """
        Returns `partnames` in the order used to identify a shader, with names beginning with "-" applied. A repeatable
        part is kept as many times as it's listed, and other parts are kept once.

        The names are sorted, except that the instances of ordered parts, which run their _first and _last text in
        nesting order, come last, in the order they're listed. So shaders that nest them differently have different
        names, and normalizing a name again doesn't change it.
        """

        removed = {i[1:] for i in partnames if i.startswith("-")}
        rv = []

        for i, depth in number_instances(partnames):
            if i.startswith("-") or i in removed:
                continue

            if depth:
                part = shader_part.get(i, None)

                if (part is None) or not part.repeatable:
                    continue

            rv.append(i)

        if ("renpy.ftl" not in rv) and (renpy.config.default_shader not in rv):
            rv.append(renpy.config.default_shader)

        return tuple(sorted(i for i in rv if not is_ordered(i))) + tuple(i for i in rv if is_ordered(i))

    def predict(self, partnames):
        partnames = self._filter_partnames(partnames)

        if partnames in self.cache:
            return

        normalized = self._normalize_partnames(partnames)

        if normalized in self.cache:
            return

        self.predicted.setdefault(normalized, partnames)

    def preload_predicted(self):
        while self.predicted:
            normalized, partnames = self.predicted.popitem(last=False)

            if normalized in self.cache:
                continue

            try:
                self._get_filtered(partnames)
            except Exception:
                if renpy.config.debug_prediction:
                    raise

            return True

        return False

    def get(self, partnames):
        """
        Gets a shader, creating it if necessary.

        `partnames`
            A tuple of strings, giving the names of the shader parts to include in
            the cache.
        """

        if renpy.config.shader_part_filter is not None:
            partnames = self._filter_partnames(partnames)

        rv = self.cache.get(partnames, None)

        if rv is not None:
            return rv

        return self._get_filtered(partnames)

    def _get_filtered(self, partnames):
        rv = self.cache.get(partnames, None)

        if rv is not None:
            return rv

        sortedpartnames = self._normalize_partnames(partnames)

        rv = self.cache.get(sortedpartnames, None)
        if rv is not None:
            self.cache[partnames] = rv
            return rv

        from renpy.gl2.gl2shader import Program, ShaderError

        def recipe(version):
            if self.program_binary_supported:
                return shader_recipe_digest(sortedpartnames, self.gles, version)

            return None

        def cached_program(version, recipe_digest):
            if not self.program_binary_supported:
                return None

            key = shader_program_key(sortedpartnames, version)

            try:
                entry = self.get_program_binary(sortedpartnames, version, recipe_digest)

                if entry is None:
                    return None

                binary, vertex, fragment, variable_specs = entry
                rv = Program(sortedpartnames, vertex, fragment, variable_specs)

                if rv.load_binary(binary):
                    return rv
            except Exception:
                renpy.display.log.write("Could not load cached shader program %r.", sortedpartnames)
                renpy.display.log.exception()

            self.discard_program_binary(key)

            return None

        current_recipe = recipe(self.version)
        rv = cached_program(self.version, current_recipe)

        if rv is not None:
            self.cache[partnames] = rv
            self.cache[sortedpartnames] = rv

            self.dirty = True

            return rv

        # If the cache missed entirely, we have to generate the source code for the
        # shaders.

        vertex_variables = []
        vertex_parts = []
        vertex_functions = []

        fragment_variables = []
        fragment_parts = []
        fragment_functions = []

        # The position of an instance of an ordered part counts the instances of ordered parts outside it.
        position = 0

        for i, depth in number_instances(sortedpartnames):
            p = shader_part.get(i, None)

            if p is None:
                raise Exception("{!r} is not a known shader part.".format(i))

            glsl = p.glsl

            if p.minimum_dialect > GLSL_DIALECTS[self.version] and i not in self.downgraded:
                self.downgraded.add(i)

                renpy.display.log.write(
                    "Shader part %r uses %s, which needs %s, but shaders are being emitted as GLSL %s "
                    "(this system reports GLSL %s). It will be translated, but may not compile.",
                    i,
                    p.minimum_feature,
                    dialect_name(p.minimum_dialect),
                    self.version,
                    self.glsl_version,
                )

            vertex, fragment = p.instantiate(depth)

            for (variables, parts, functions), all_variables, all_parts, all_functions in (
                (vertex, vertex_variables, vertex_parts, vertex_functions),
                (fragment, fragment_variables, fragment_parts, fragment_functions),
            ):
                all_variables.extend(variables)

                for prio, nm, text in parts:
                    if prio == FIRST:
                        # Before every numbered priority, outermost first.
                        all_parts.append((-math.inf, "", position, text, glsl))
                    elif prio == LAST:
                        # After every numbered priority, innermost first.
                        all_parts.append((math.inf, "", -position, text, glsl))
                    else:
                        # The parts are sorted, so the negative depth makes the innermost instance run first.
                        all_parts.append((prio, nm, -depth, text, glsl))

                all_functions.append((i, depth, functions, glsl))

            if p.ordered:
                position += 1

        # Functions are included in the order of the parts' names, however ordered parts are nested, so that a part can
        # use a function another part defines, as it could before ordered parts existed.
        vertex_functions = [i[2:] for i in sorted(vertex_functions, key=lambda i: i[:2])]
        fragment_functions = [i[2:] for i in sorted(fragment_functions, key=lambda i: i[:2])]

        # A varying's two halves come from different parts, so its qualifiers are only
        # consistent once both stages have been considered together.
        vertex_variables, fragment_variables = link_variables(vertex_variables, fragment_variables)

        def build(version, recipe_digest, check_cache):
            if check_cache:
                cached = cached_program(version, recipe_digest)

                if cached is not None:
                    return cached

            vertex = source(vertex_variables, vertex_parts, vertex_functions, False, self.gles, version)
            fragment = source(fragment_variables, fragment_parts, fragment_functions, True, self.gles, version)

            self.log_shader("vertex", sortedpartnames, vertex)
            self.log_shader("fragment", sortedpartnames, fragment)

            rv = Program(sortedpartnames, vertex, fragment)

            if self.program_binary_supported:
                rv.make_binary_retrievable()

            rv.load()
            self.store_program_binary(sortedpartnames, version, recipe_digest, rv)

            return rv

        try:
            rv = build(self.version, current_recipe, False)

        except ShaderError as e:
            # The context claimed to support the version we picked, but this
            # shader didn't survive being emitted in it. Drop back to the oldest
            # dialect every part in it can be emitted in, for the rest of the
            # session.

            dialect = max(shader_part[i].minimum_dialect for i in sortedpartnames)

            fallback = dialect_version(self.gles, dialect)

            if self.pinned or (fallback >= self.version):
                raise

            failed_version = self.version
            fallback_recipe = recipe(fallback)
            rv = build(fallback, fallback_recipe, True)
            self.version = fallback

            renpy.display.log.write(
                "Shader %r did not compile as GLSL %s, so shaders will be emitted as GLSL %s "
                "for the rest of this session. This system reports supporting GLSL %s. The error was: %s",
                sortedpartnames,
                failed_version,
                fallback,
                self.glsl_version,
                e,
            )

        self.cache[partnames] = rv
        self.cache[sortedpartnames] = rv

        self.dirty = True

        return rv

    def check(self, partnames):
        """
        Returns true if every part in partnames is a known part, or False
        otherwise.
        """

        for i in partnames:
            if i not in shader_part:
                return False

        return True

    def save(self):
        """
        Saves the list of shaders to the file.
        """

        self.save_program_cache()

        if not self.dirty:
            return

        if not renpy.config.developer:
            return

        fn = "<unknown>"

        try:
            fn = os.path.join(renpy.config.gamedir, renpy.loader.get_path(self.filename))

            tmp = fn + ".tmp"

            with open(tmp, "w", encoding="utf-8") as f:
                shaders = set(self.cache.keys()) | self.missing

                for i in sorted(shaders):
                    f.write(" ".join(i) + "\n")

            try:
                os.unlink(fn)
            except Exception:
                pass

            os.rename(tmp, fn)

            self.dirty = False

        except Exception:
            renpy.display.log.write("Saving shaders to {!r}:".format(fn))
            renpy.display.log.exception()

    def load(self):
        """
        Loads the list of shaders from the file, and compiles all shaders
        for which the parts exist, and for which compilation can succeed.
        """

        try:
            with renpy.loader.load(self.filename) as f:
                for l in f:
                    l = l.strip().decode("utf-8")
                    partnames = tuple(l.strip().split())

                    if not partnames:
                        continue

                    if not self.check(partnames):
                        self.missing.add(partnames)
                        continue

                    try:
                        self._get_filtered(limit_instances(self._filter_partnames(partnames), partnames))
                    except Exception:
                        renpy.display.log.write("Precompiling shader {!r}:".format(partnames))
                        renpy.display.log.exception()
                        self.missing.add(partnames)
        except Exception:
            renpy.display.log.write("Could not open {!r}:".format(self.filename))
            return

    def clear(self):
        """
        Clears the shader cache and the shaders inside it.
        """

        self.cache.clear()
        self.missing.clear()
        self.predicted.clear()

    def log_shader(self, kind, partnames, text):
        """
        Logs the shader text to the log.
        """

        if not renpy.config.log_gl_shaders:
            return

        name = kind + " " + ", ".join(partnames) + " "
        name = name + "-" * max(0, 80 - len(name))

        renpy.display.log.write("%s", name)
        renpy.display.log.write("%s", text)
        renpy.display.log.write("-" * 80)
