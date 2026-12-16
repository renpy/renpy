#cython: profile=False
#@PydevCodeAnalysisIgnore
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

from __future__ import print_function
from typing import Literal

DEF ANGLE = False

from libc.stdlib cimport malloc, free
from libc.math cimport roundf
from renpy.pygame.sdl cimport *
from renpy.uguu.gl cimport *
import renpy.gl2.gl2functions

from renpy.pygame.surface cimport Surface

import renpy
import renpy.pygame as pygame

import os
import os.path
import weakref
import array
import time
import math
import random

import renpy.uguu.gl as uguugl

cimport renpy.display.render as render
from renpy.display.render cimport Render, MATRIX_PROJECTION, MATRIX_VIEW, MATRIX_MODEL
from renpy.display.matrix cimport Matrix, MatrixStack

cimport renpy.gl2.gl2texture as gl2texture

from renpy.gl2.gl2mesh import drain_dead_buffers
from renpy.gl2.gl2mesh cimport Mesh
from renpy.gl2.gl2mesh3 cimport Mesh3
from renpy.gl2.gl2polygon cimport Polygon
from renpy.gl2.gl2model cimport GL2Model

from renpy.gl2.gl2texture import Texture, TextureLoader
from renpy.gl2.gl2shader cimport Program
from renpy.gl2.gl2shader import supports_program_binaries
from renpy.gl2.gl2shadercache import ShaderCache, localize_uniforms, parse_glsl_version
from renpy.gl2.gl2statecache cimport GLStateCache

try:
    import emscripten
except ImportError:
    emscripten = None

# Cache various externals, so we can use them more efficiently.
cdef int DISSOLVE, IMAGEDISSOLVE, PIXELLATE
DISSOLVE = renpy.display.render.DISSOLVE
IMAGEDISSOLVE = renpy.display.render.IMAGEDISSOLVE
PIXELLATE = renpy.display.render.PIXELLATE

cdef Matrix IDENTITY
IDENTITY = renpy.display.render.IDENTITY

# Should we try to vsync?
vsync = True

# Oversamples that differ by less than this share a render's cached texture. At this size, the
# textures differ by about a pixel in every thousand.
cdef double OVERSAMPLE_TOLERANCE = 0.001

cdef GLenum CONTEXT_PROFILE_MASK = 0x9126
cdef GLint CONTEXT_CORE_PROFILE_BIT = 0x00000001

CORE_PROFILE_ONLY_FUNCTIONS = {
    "glBindVertexArray",
    "glDeleteVertexArrays",
    "glGenVertexArrays",
    "glGetStringi",
}


cdef object get_gl_string(GLenum name):
    """
    Returns the string the GL context reports for `name` or None if it
    doesn't provide one.
    """

    cdef const char *s = <const char *> glGetString(name)

    if s == NULL:
        return None

    return s.decode("utf-8", "replace")


def supports_framebuffer_invalidation(gles, version, extensions, angle=False):
    """
    Returns true if depth should be invalidated on the context, described by
    `gles`, its GL_VERSION string `version`, its set of `extensions`, and
    `angle`, true if the angle2 renderer is in use. This requires
    glInvalidateFramebuffer: GLES 3.0 (including WebGL 2), desktop GL 4.3, or
    desktop GL with GL_ARB_invalidate_subdata. The caller must also check the
    function was loaded. The function pointer alone isn't trusted, as desktop
    drivers may return one for functions they don't support.

    ANGLE provides the function, but is excluded: Ren'Py uses it on Direct3D
    11 with desktop GPUs, which gain nothing from invalidation, and discarding
    depth and stencil there is suspected of corrupting the whole frame on
    some drivers (#7587). Besides `angle`, ANGLE is recognized by its
    GL_VERSION string, as the gles2 renderer on Windows can get an ANGLE
    context too.
    """

    if angle or "ANGLE" in (version or ""):
        return False

    version = parse_glsl_version(version)

    if version is None:
        return False

    if gles:
        if version < 300:
            return False
    elif version < 430 and "GL_ARB_invalidate_subdata" not in extensions:
        return False

    return True


cdef set get_gl_extensions_list():
    """
    Returns the set of extensions via the indexed GL_EXTENSIONS query.
    """

    cdef GLint num = 0
    cdef const char *s
    cdef int i

    extensions = set()

    glGetIntegerv(GL_NUM_EXTENSIONS, &num)

    for i in range(num):
        s = <const char *> glGetStringi(GL_EXTENSIONS, i)

        if s != NULL:
            extensions.add(s.decode("utf-8", "replace"))

    return extensions


cdef void clear_color_buffer(int x, int y, int width, int height) noexcept nogil:
    glEnable(GL_SCISSOR_TEST)
    glScissor(x, y, width, height)
    glClear(GL_COLOR_BUFFER_BIT)
    glDisable(GL_SCISSOR_TEST)


cdef class GL2Draw:

    def __init__(self, name):

        # Are we in gles mode?
        self.gles = (name == "gles2") or (name == "angle2")

        # How about angle mode?
        self.angle = (name == "angle2")

        # The screen.
        self.window = None

        # The virtual size of the screen, as requested by the game.
        self.virtual_size = None

        # The physical size of the window we got.
        self.physical_size = None

        # Tracks the window size and position, so they're saved in the
        # preferences only once the window stops changing.
        self.window_geometry_debouncer = renpy.display.core.WindowGeometryDebouncer()

        # The time of the last redraw.
        self.last_redraw_time = 0

        # The time between redraws.
        self.redraw_period = .2

        # Info.
        self.info = { "resizable" : True, "additive" : True, "renderer" : name, "models" : True }

        # We don't use a fullscreen surface, so this needs to be set
        # to None at all times.
        self.fullscreen_surface = None

        # The display info, from pygame.
        self.display_info = None

        # The DPI scale factor.
        self.dpi_scale = pygame.display.get_display_content_scale()

        # The number of frames to draw fast if the screen needs to be
        # updated.
        self.fast_redraw_frames = 0

        # The shader cache,
        self.shader_cache = None

        self.gl_extensions = set()

        self.state_cache = GLStateCache()
        self.default_vao = 0

        # Has the position of this window ever been set?
        self.ever_set_position = False

        # Was the window maximized the last time update was called?
        self.maximized = False

        # The old value of fullscreen.
        self.old_fullscreen = False

        # Should mipmaps be generated when mipmap == "auto"?
        self.auto_mipmap = False

    def get_texture_size(self):
        """
        Returns the amount of memory locked up in textures.
        """

        if self.texture_loader is None:
            return 0, 0

        return self.texture_loader.get_texture_size()

    def select_physical_size(self, physical_size):
        """
        *Internal* Determines the 'best' physical size to use, and returns
        it.
        """

        limit_physical_size = True

        if physical_size and renpy.game.preferences.window_position_layout == renpy.game.interface.get_display_layout():
            limit_physical_size = False

        # Are we maximized?
        old_surface = pygame.display.get_surface()
        if old_surface is not None:
            flags = old_surface.get_flags()
            maximized = (flags & pygame.WINDOW_MAXIMIZED) and not (flags & (pygame.WINDOW_FULLSCREEN|pygame.WINDOW_FULLSCREEN_DESKTOP))
        else:
            maximized = renpy.game.preferences.maximized

        # Information about the virtual size.
        vwidth, vheight = self.virtual_size
        virtual_ar = 1.0 * vwidth / vheight

        # The requested size.
        pwidth, pheight = physical_size

        if pwidth is None:
            pwidth = vwidth
            pheight = vheight

        # If a DPI scale is present, take it into account.
        pwidth *= self.dpi_scale
        pheight *= self.dpi_scale

        # Determine the visible area of the screen.
        info = renpy.display.get_info()

        visible_w = info.current_w
        visible_h = info.current_h

        # Determine the visible area of the current head.
        bounds = pygame.display.get_display_bounds()[0]

        renpy.display.log.write("primary display bounds: %r", bounds)

        head_w = bounds[2] - 102
        head_h = bounds[3] - 102

        # Figure out the default window size.
        bound_w = min(visible_w, head_w)
        bound_h = min(visible_h, head_h)

        self.info["max_window_size"] = (
            round(min(bound_h * virtual_ar, bound_w)),
            round(min(bound_w / virtual_ar, bound_h)),
            )

        test_window_size = renpy.test.testexecution.get_test_window_size()
        if test_window_size is not None:
            self.dpi_scale = 1.0
            self.info["max_window_size"] = test_window_size
            return test_window_size

        if (not renpy.mobile) and (not maximized):

            if limit_physical_size:

                # Limit to the visible area
                pwidth = min(visible_w, pwidth)
                pheight = min(visible_h, pheight)

                pwidth = min(pwidth, head_w)
                pheight = min(pheight, head_h)

            # Has to be a one-liner as the two values depend on each other.
            pwidth, pheight = min(pheight * virtual_ar, pwidth), min(pwidth / virtual_ar, pheight)

        # Limit to integers.
        pwidth = round(pwidth)
        pheight = round(pheight)

        # Keep a minimum size.
        pwidth = max(pwidth, 256)
        pheight = max(pheight, 256)

        return pwidth, pheight

    def select_framerate(self):
        """
        *Internal*
        This selects the framerate to use, the GL swap interval, and various
        other framerate-related intervals and parameters.
        """

        global vsync

        info = renpy.display.get_info()

        target_framerate = renpy.game.preferences.gl_framerate
        refresh_rate = info.refresh_rate

        if not refresh_rate:
            refresh_rate = 60

        if target_framerate is None:
            sync_frames = 1
        else:
            sync_frames = int(round(1.0 * refresh_rate) / target_framerate)
            if sync_frames < 1:
                sync_frames = 1

        if renpy.game.preferences.gl_tearing:
            sync_frames = -sync_frames

        vsync = int(os.environ.get("RENPY_GL_VSYNC", sync_frames))

        renpy.display.interface.frame_duration = 1.0 * abs(vsync) / refresh_rate

        renpy.display.log.write("swap interval: %r frames", vsync)

    def gl_context_versions(self, gles):
        """
        Returns the list of (major, minor, profile) contexts to try, in order,
        until one of them can be created.

        Desktop: GL 3.3 compatibility, then GL 3.3 core, then GL 2.0
        compatibility.
        """

        if gles:
            return [ (3, 0, pygame.GL_CONTEXT_PROFILE_ES) ]

        return [
            (3, 3, pygame.GL_CONTEXT_PROFILE_COMPATIBILITY),
            (3, 3, pygame.GL_CONTEXT_PROFILE_CORE),
            (2, 0, pygame.GL_CONTEXT_PROFILE_COMPATIBILITY),
            ]

    def select_gl_attributes(self, gles, version=None):
        """
        *Internal*
        Selects the GL attributes and hints to use.

        `version`
            A (major, minor, profile) tuple giving the context to request. If
            None, the first entry from gl_context_versions is used.
        """

        global vsync

        if version is None:
            version = self.gl_context_versions(gles)[0]

        major, minor, profile = version

        pygame.display.gl_reset_attributes()

        pygame.display.gl_set_attribute(pygame.GL_RED_SIZE, 8)
        pygame.display.gl_set_attribute(pygame.GL_GREEN_SIZE, 8)
        pygame.display.gl_set_attribute(pygame.GL_BLUE_SIZE, 8)
        pygame.display.gl_set_attribute(pygame.GL_ALPHA_SIZE, 8)

        if renpy.config.depth_size:
            pygame.display.gl_set_attribute(pygame.GL_DEPTH_SIZE, renpy.config.depth_size)

        if not renpy.config.gl_vsync:
            vsync = 0

        pygame.display.gl_set_attribute(pygame.GL_SWAP_CONTROL, vsync)

        pygame.display.hint("SDL_OPENGL_ES_DRIVER", "1" if gles else "0")
        pygame.display.gl_set_attribute(pygame.GL_CONTEXT_MAJOR_VERSION, major)
        pygame.display.gl_set_attribute(pygame.GL_CONTEXT_MINOR_VERSION, minor)
        pygame.display.gl_set_attribute(pygame.GL_CONTEXT_PROFILE_MASK, profile)

        if renpy.config.gl_set_attributes is not None:
            renpy.config.gl_set_attributes()


    def get_window_position(self, physical_size=None):
        """
        Determines the position of the window, based on what's stored
        in preferences.

        The stored position is used only when the total display size hasn't
        changed, and the window would not overlap the edge of the screen.
        """

        default = (pygame.WINDOWPOS_CENTERED, pygame.WINDOWPOS_CENTERED)

        if "RENPY_CENTER_WINDOW" in os.environ:
            return default

        if renpy.display.interface.safe_mode:
            return default

        if not (renpy.linux or renpy.windows or renpy.macintosh):
            return default

        if not renpy.game.preferences.restore_window_position:
            return default

        layout = renpy.game.interface.get_display_layout()

        if renpy.game.preferences.window_position_layout != layout:
            return default

        pos = renpy.game.preferences.window_position

        for rect in layout:

            if pos[0] < rect[0] or pos[1] < rect[1]:
                continue

            if physical_size is not None:
                pwidth, pheight = physical_size
                if pos[0] + pwidth > rect[0] + rect[2] or pos[1] + pheight > rect[1] + rect[3]:
                    continue

            return pos

        return default

    def init(self, virtual_size):
        """
        This changes the video mode. It also initializes OpenGL, if it
        can. It returns True if it was successful, or False if OpenGL isn't
        working for some reason.
        """

        self.virtual_size = virtual_size
        vwidth, vheight = virtual_size

        self.window_geometry_debouncer = renpy.display.core.WindowGeometryDebouncer()

        global vsync

        if not renpy.config.gl_enable:
            renpy.display.log.write("GL Disabled.")
            return False

        if renpy.mobile:
            physical_size = (None, None)
        elif renpy.game.preferences.physical_size is None:
            physical_size = (renpy.config.physical_width, renpy.config.physical_height)
        else:
            physical_size = renpy.game.preferences.physical_size

        self.dpi_scale = pygame.display.get_display_content_scale()

        pwidth, pheight = self.select_physical_size(physical_size)
        test_window_size = renpy.test.testexecution.get_test_window_size()

        if test_window_size is not None:
            fullscreen = False
        elif renpy.android or renpy.ios:
            fullscreen = True
        elif renpy.emscripten:
            fullscreen = False
        else:
            fullscreen = renpy.game.preferences.fullscreen

        # Handle swap control.
        target_framerate = renpy.game.preferences.gl_framerate
        refresh_rate = renpy.display.get_info().refresh_rate

        if not refresh_rate:
            refresh_rate = 60

        if target_framerate is None:
            sync_frames = 1
        else:
            sync_frames = int(round(1.0 * refresh_rate) / target_framerate)
            if sync_frames < 1:
                sync_frames = 1

        if renpy.game.preferences.gl_tearing:
            sync_frames = -sync_frames

        vsync = int(os.environ.get("RENPY_GL_VSYNC", sync_frames))

        renpy.display.interface.frame_duration = 1.0 * abs(vsync) / refresh_rate

        renpy.display.log.write("swap interval: %r frames", vsync)

        # Determine the GLES mode, the actual window size to request, and the
        # window flags to use. (These are platform dependent.)
        gles = self.gles
        window_flags = pygame.OPENGL | pygame.DOUBLEBUF

        if renpy.android:
            pwidth = 0
            pheight = 0
            gles = True

        elif renpy.ios:
            window_flags |= pygame.WINDOW_HIGH_PIXEL_DENSITY | pygame.RESIZABLE
            pwidth = 0
            pheight = 0
            gles = True

        else:
            if not renpy.windows or renpy.config.windows_high_pixel_density:
                window_flags |= pygame.WINDOW_HIGH_PIXEL_DENSITY

            if renpy.config.gl_resize:
                window_flags |= pygame.RESIZABLE

        if renpy.config.gl2_modify_window_flags is not None:
            window_flags = renpy.config.gl2_modify_window_flags(window_flags)

        if test_window_size is not None:
            window_flags &= ~(pygame.WINDOW_HIGH_PIXEL_DENSITY | pygame.RESIZABLE)

        # Opens the window.
        #
        # If we're in fullscreen, tries to get a fullscreen window. If that fails,
        # or fullscreen is False, tries to open a normal window.

        self.window = None

        for version in self.gl_context_versions(gles):

            renpy.display.log.write(
                "Requesting OpenGL%s %d.%d%s.",
                " ES" if gles else "", version[0], version[1],
                " core" if version[2] == pygame.GL_CONTEXT_PROFILE_CORE else "")

            # Select the GL attributes and hints.
            self.select_gl_attributes(gles, version)

            if fullscreen:
                try:
                    renpy.display.log.write("Fullscreen mode.")

                    self.window = pygame.display.set_mode((0, 0), pygame.WINDOW_FULLSCREEN_DESKTOP | window_flags)
                except pygame.error as e:
                    renpy.display.log.write("Opening in fullscreen failed: %r", e)

                    self.window = None

            if self.window is None:
                if renpy.game.preferences.maximized and test_window_size is None:
                    window_flags |= pygame.WINDOW_MAXIMIZED
                    pos = (pygame.WINDOWPOS_UNDEFINED, pygame.WINDOWPOS_UNDEFINED)
                else:
                    self.ever_set_position = True
                    pos = self.get_window_position((pwidth, pheight))

                try:
                    renpy.display.log.write("Windowed mode.")

                    self.window = pygame.display.set_mode((pwidth, pheight), window_flags, pos=pos)
                except pygame.error as e:
                    renpy.display.log.write("Could not get pygame screen: %r", e)

                    self.window = None

            if self.window is not None:
                break

        if self.window is None:
            if gles:
                renpy.display.log.write(
                    "Could not create an OpenGL ES 3.0 context, which Ren'Py requires.")

            return False

        # Nothing is bound in the new context, and any buffers of a previous
        # one died with it.
        self.default_vao = 0
        self.state_cache.new_context(False)

        # Initialize OpenGL.

        if "RENPY_FAIL_" + self.info["renderer"].upper() in os.environ:
            self.quit()
            return False

        if renpy.emscripten:
            emscripten.webgl_enable_extension("EXT_texture_filter_anisotropic")

        # Load uguu, and init GL.
        renpy.uguu.gl.clear_missing_functions()
        renpy.uguu.gl.load()
        if renpy.uguu.gl.check_missing_functions(("glGetIntegerv", "glGetString")):
            return False

        # Log the GL version.
        vendor = self.info["gpu_vendor"] = get_gl_string(GL_VENDOR)
        renpy.display.log.write(f"Vendor: {vendor!r}")

        renderer = self.info["gpu_name"] = get_gl_string(GL_RENDERER)
        renpy.display.log.write(f"Renderer: {renderer!r}")

        version = self.info["gpu_driver_version"] = get_gl_string(GL_VERSION)
        renpy.display.log.write(f"Version: {version!r}")

        self.state_cache.new_context(self.context_uses_core_profile(version))

        required_functions = renpy.gl2.gl2functions.required_functions

        if not self.state_cache.core_profile:
            required_functions = set(required_functions) - CORE_PROFILE_ONLY_FUNCTIONS

        if renpy.uguu.gl.check_missing_functions(required_functions):
            return False

        if self.state_cache.core_profile:
            self.create_default_vao()

        # The context may be reused from a renderer that existed before an utter restart,
        # with its state (like the bound array buffer) left behind. Force the GL state to match
        # the cache, as textures can be loaded before the first draw_render resets it.
        self.state_cache.reset()

        # The shading language version the context actually provides, which
        # is what decides the dialect shaders are emitted in. This is read
        # directly from the context.
        glsl = get_gl_string(GL_SHADING_LANGUAGE_VERSION)

        renpy.display.log.write(f"Shading language version: {glsl!r}")

        glsl_version = parse_glsl_version(glsl)

        self.info["glsl_version"] = glsl_version

        self.display_info = renpy.display.get_info()
        renpy.display.log.write(f"Display Info: {self.display_info}")

        if self.state_cache.core_profile:
            extensions = get_gl_extensions_list()
        else:
            extensions_string = get_gl_string(GL_EXTENSIONS)
            extensions = set(extensions_string.split(" ")) if extensions_string is not None else set()

        self.gl_extensions = extensions

        if renpy.config.log_gl_extensions:

            renpy.display.log.write("Extensions:")

            for i in sorted(extensions):
                renpy.display.log.write("    %s", i)

        self.invalidate_depth_supported = (
            supports_framebuffer_invalidation(self.gles, version, extensions, angle=self.angle)
            and glInvalidateFramebuffer != NULL)
        renpy.display.log.write(
            "Depth invalidation: %s", "supported" if self.invalidate_depth_supported else "not supported")

        # Do additional setup needed.
        renpy.display.pgrender.set_rgba_masks()

        if renpy.android or renpy.ios:
            self.redraw_period = 1.0

        elif renpy.emscripten:
            # give back control to browser regularly
            self.redraw_period = 0.1

        driver = (vendor, renderer, version, glsl)
        binary_supported = supports_program_binaries(self.gles, version, extensions)
        self.shader_cache = ShaderCache("cache/shaders.txt", self.gles, glsl_version, driver, binary_supported)

        renpy.display.log.write("Emitting shaders as GLSL %s.", self.shader_cache.version)

        # Initialize the texture loader.
        self.texture_loader = TextureLoader(self)

        self.on_resize(first=True)

        return True

    cdef bint context_uses_core_profile(GL2Draw self, object version) except *:
        cdef object parsed_version = parse_glsl_version(version)
        cdef GLint profile = 0

        if self.gles or parsed_version is None or parsed_version < 320:
            return False

        glGetIntegerv(CONTEXT_PROFILE_MASK, &profile)

        return profile & CONTEXT_CORE_PROFILE_BIT

    cdef void create_default_vao(GL2Draw self) noexcept nogil:
        cdef GLuint vao = 0

        glGenVertexArrays(1, &vao)
        glBindVertexArray(vao)

        self.default_vao = vao

    def on_resize(self, first=False, full_reset=False):

        if first:
            full_reset = True

        if renpy.android or renpy.ios or renpy.emscripten:
            full_reset = True

        if not first:
            self.quit_fbo()
            if full_reset:
                self.shader_cache.clear()

                # Free the texture loader's program now, before any new program exists. If the context has been
                # replaced, freeing it after the new context reuses its number would delete a new program.
                self.texture_loader.ftl_program = None

                # Delete the textures that can be freed while the old context is current, before new_context
                # makes the loader forget them. If no context is current, they stay queued.
                renpy.display.interface.kill_textures()

        if full_reset:
            # On the first call, init has just set up the context, so there's nothing to replace.
            force_new = renpy.display.interface.gl_context_force_new and not first
            renpy.display.interface.gl_context_force_new = False

            # The context may have been replaced, so the GL state below is reset either way.
            replaced = pygame.display.get_window().recreate_gl_context(always=force_new)

            # A restored WebGL context keeps its handle, but loses its objects.
            replaced = replaced or renpy.display.interface.gl_context_objects_lost
            renpy.display.interface.gl_context_objects_lost = False

            if not first:
                # A replaced context took its textures with it, and their numbers may be reused. A kept context
                # deletes the textures that stayed queued because no context was current before.
                if replaced:
                    self.texture_loader.new_context()
                else:
                    self.texture_loader.cleanup()

                # Delete the GL objects the state cache is about to forget, in case the context was kept. If it
                # was replaced, the new context doesn't have these names yet, so deleting them does nothing.
                drain_dead_buffers(self.state_cache)
                self.state_cache.delete_scratch_buffers()

                if self.default_vao:
                    glDeleteVertexArrays(1, &self.default_vao)
                    self.default_vao = 0

                # Mesh buffers survive in a kept context, so only a replaced one starts a new buffer generation.
                self.state_cache.new_context(self.context_uses_core_profile(get_gl_string(GL_VERSION)), replaced)

                if self.state_cache.core_profile:
                    self.create_default_vao()

                # Make the new context's GL state match the cache.
                self.state_cache.reset()

            elif renpy.emscripten:
                renpy.display.interface.kill_textures()

        # Are we in fullscreen mode?
        if renpy.emscripten:
            fullscreen = bool(emscripten.run_script_int("isFullscreen()"))
        else:
            fullscreen = bool(pygame.display.get_window().get_window_flags() & (pygame.WINDOW_FULLSCREEN_DESKTOP | pygame.WINDOW_FULLSCREEN))

        # Are we maximized?
        maximized = bool(pygame.display.get_window().get_window_flags() & pygame.WINDOW_MAXIMIZED) and not fullscreen and renpy.config.gl_resize

        # See if we've ever set the screen position, and if not, center the window.
        if not fullscreen and not maximized and not self.ever_set_position and not renpy.emscripten:
            self.ever_set_position = True
            pygame.display.get_window().set_position(self.get_window_position())

        # Get the size of the created screen.
        pwidth, pheight = renpy.display.core.get_size()

        vwidth, vheight = self.virtual_size

        self.physical_size = (pwidth, pheight)
        self.drawable_size = pygame.display.get_drawable_size()

        renpy.display.log.write("Screen sizes: virtual=%r physical=%r drawable=%r" % (self.virtual_size, self.physical_size, self.drawable_size))

        # Update the preferences.
        renpy.game.preferences.fullscreen = fullscreen
        renpy.game.interface.fullscreen = fullscreen

        if not fullscreen:
            renpy.game.preferences.maximized = maximized

        if renpy.config.adjust_view_size is not None:
            view_width, view_height = renpy.config.adjust_view_size(pwidth, pheight)
        else:

            # Figure out the virtual box, which includes padding around
            # the borders.
            physical_ar = 1.0 * pwidth / pheight

            ratio = min(1.0 * pwidth / vwidth, 1.0 * pheight / vheight)

            view_width = max(int(vwidth * ratio), 1)
            view_height = max(int(vheight * ratio), 1)

        px_padding = pwidth - view_width
        py_padding = pheight - view_height

        x_padding = px_padding * vwidth / view_width
        y_padding = py_padding * vheight / view_height

        # The position of the physical screen, in virtual pixels
        # (x, y, w, h). Since the physical screen will always contain
        # the virtual screen, the corners are often off the virtual
        # screen.
        self.virtual_box = (
            -x_padding / 2.0,
            -y_padding / 2.0,
             vwidth + x_padding,
             vheight + y_padding)

        # The location of the virtual screen on the physical screen, in
        # physical pixels.
        self.physical_box = (
            px_padding / 2,
            py_padding / 2,
            pwidth - px_padding,
            pheight - py_padding,
            )

        # The scaling factor of physical_pixels to drawable pixels.
        self.draw_per_phys = 1.0 * self.drawable_size[0] / self.physical_size[0]

        # The location of the viewport, in drawable pixels.
        self.drawable_viewport = tuple(i * self.draw_per_phys for i in self.physical_box)

        dwidth = self.drawable_viewport[2]
        dheight = self.drawable_viewport[3]

        # How many drawable pixels there are per virtual pixel?
        self.draw_per_virt = 1.0 * self.drawable_viewport[2] / vwidth

        # Matrices that transform from virtual space to drawable space, and vice versa.
        self.virt_to_draw = Matrix2D(1.0 * dwidth / vwidth, 0, 0, 1.0 * dheight / vheight)
        self.draw_to_virt = Matrix2D(1.0 * vwidth / dwidth, 0, 0, 1.0 * vheight / dheight)

        self.draw_transform = Matrix.cscreen_projection(self.drawable_viewport[2], self.drawable_viewport[3])

        self.init_fbo()

        if full_reset:
            self.shader_cache.load()
            self.texture_loader.init()
        else:
            self.texture_loader.cleanup()

        self.auto_mipmap = self.draw_per_virt < 0.75

    def resize(self):
        """
        Documented in renderer.
        """

        fullscreen = renpy.game.preferences.fullscreen

        if renpy.emscripten:
            fullscreen = False
        elif renpy.android or renpy.ios:
            fullscreen = True

        if renpy.game.preferences.physical_size:
            width = renpy.game.preferences.physical_size[0] or self.virtual_size[0]
            height = renpy.game.preferences.physical_size[1] or self.virtual_size[1]
        else:
            width = self.virtual_size[0]
            height = self.virtual_size[1]

        width *= self.dpi_scale
        height *= self.dpi_scale

        if not renpy.android or renpy.ios or renpy.emscripten:
            max_w, max_h = self.info["max_window_size"]
            width = min(width, max_w)
            height = min(height, max_h)

        width = max(width, 256)
        height = max(height, 256)

        if fullscreen:
            maximized = False
        else:
            maximized = renpy.game.preferences.maximized

        test_window_size = renpy.test.testexecution.get_test_window_size()
        if test_window_size is not None:
            self.dpi_scale = 1.0
            width, height = test_window_size
            fullscreen = False
            maximized = False

        renpy.display.log.write("Requested resize to %dx%d, fullscreen=%d, maximized=%d", width, height, fullscreen, maximized)
        pygame.display.get_window().resize((width, height), opengl=True, fullscreen=fullscreen, maximized=maximized)

        renpy.display.interface.fullscreen = fullscreen

    def update(self, force=False):
        """
        Documented in renderer.
        """

        flags = pygame.display.get_window().get_window_flags()

        if renpy.emscripten:
            fullscreen = bool(emscripten.run_script_int("isFullscreen()"))
        else:
            fullscreen = bool(flags & (pygame.WINDOW_FULLSCREEN_DESKTOP | pygame.WINDOW_FULLSCREEN))

        maximized = bool(flags & pygame.WINDOW_MAXIMIZED)

        size = renpy.display.core.get_size()
        drawable_size = pygame.display.get_drawable_size()

        dpi_changed = False

        window_display_scale = pygame.display.get_window_display_scale()

        if window_display_scale is None or window_display_scale <= 0.0:
            window_display_scale = 1.0

        window_pixel_density = pygame.display.get_window_pixel_density()

        if window_pixel_density is None or window_pixel_density <= 0.0:
            window_pixel_density = 1.0

        window_dpi_scale = window_display_scale / window_pixel_density

        # SDL computes the pixel density from the integer window and drawable
        # sizes, so with fractional scaling (e.g. Wayland at 175%) it can differ
        # from the display scale by rounding error. Snap scales within that error
        # of a multiple of 0.25, as acting on the error resizes the window, which
        # changes the rounding error, which causes another resize, and so on forever.
        nearest_dpi_scale = round(window_dpi_scale * 4.0) / 4.0
        if nearest_dpi_scale > 0.0 and abs(window_dpi_scale - nearest_dpi_scale) < 0.01:
            window_dpi_scale = nearest_dpi_scale

        if renpy.test.testexecution.get_test_window_size() is not None:
            window_dpi_scale = 1.0

        dpi_changed = abs(window_dpi_scale - self.dpi_scale) >= 0.01

        if dpi_changed:
            if not fullscreen and not maximized and self.physical_size is not None:
                logical_width, logical_height = self.get_physical_size()
                target_size = (
                    round(logical_width * window_dpi_scale),
                    round(logical_height * window_dpi_scale),
                )

                self.dpi_scale = window_dpi_scale

                if target_size != size:
                    pygame.display.get_window().resize(
                        target_size,
                        opengl=True,
                        fullscreen=False,
                        maximized=False,
                    )
                    size = renpy.display.core.get_size()
                    drawable_size = pygame.display.get_drawable_size()
            else:
                self.dpi_scale = window_dpi_scale

        if (
            (force) or
            (fullscreen != renpy.display.interface.fullscreen) or
            (size != self.physical_size) or
            (drawable_size != self.drawable_size) or
            (self.maximized != maximized) or
            dpi_changed
        ):

            self.maximized = maximized
            full_reset = renpy.display.interface.display_reset
            renpy.display.interface.before_resize()
            self.on_resize(full_reset=full_reset)

            rv = True
        else:
            rv = False

        self.save_window_geometry(fullscreen)

        return rv

    def save_window_geometry(self, fullscreen):
        """
        Saves the window size and position in the preferences, once they have
        stayed the same for renpy.display.core.WINDOW_GEOMETRY_STABLE_TIME
        seconds while the window is not fullscreen, maximized, minimized, or
        hidden. Waiting lets window animations, like the asynchronous
        fullscreen transition on macOS, finish before anything is saved.

        `fullscreen` is True if the window is fullscreen.
        """

        if self.physical_size is None:
            return

        window = pygame.display.get_window()
        flags = window.get_window_flags()

        ineligible = (
            fullscreen or
            renpy.display.interface.fullscreen or
            renpy.mobile or
            (renpy.test.testexecution.get_test_window_size() is not None) or
            (flags & (pygame.WINDOW_MAXIMIZED | pygame.WINDOW_MINIMIZED | pygame.WINDOW_HIDDEN))
        )

        if ineligible:
            geometry = None
        else:
            if renpy.windows or renpy.macintosh or renpy.linux:
                position = window.get_position()
            else:
                position = None

            geometry = (self.get_physical_size(), position)

        # Window animations run in real time, so this uses a clock that
        # RENPY_TIMEWARP doesn't scale.
        geometry = self.window_geometry_debouncer.check(geometry, time.monotonic())

        if geometry is None:
            return

        size, position = geometry

        renpy.game.preferences.physical_size = size

        if position is not None:
            renpy.game.preferences.window_position = position
            renpy.game.preferences.window_position_layout = renpy.game.interface.get_display_layout()

    def quit(GL2Draw self):
        """
        Called when terminating the use of the OpenGL context.
        """

        self.kill_textures()

        if self.texture_loader is not None:
            self.texture_loader.quit()
            self.texture_loader = None

        self.quit_fbo()

        if self.shader_cache is not None:
            self.shader_cache.save()

        self.state_cache.delete_scratch_buffers()

        if self.default_vao:
            glDeleteVertexArrays(1, &self.default_vao)
            self.default_vao = 0


    cdef void change_fbo(self, GLuint fbo):
        """
        *Internal*
        Change the FBO.
        """
        if self.current_fbo != fbo:
            glBindFramebuffer(GL_FRAMEBUFFER, fbo)
            self.current_fbo = fbo

    cdef void invalidate_depth(self):
        """
        *Internal*
        Tells the driver the depth buffer of the current framebuffer, and the
        stencil buffer of the window, needn't be kept, so tiled GPUs can skip
        writing them back to memory. This must be called after the last draw
        into a framebuffer and before switching away from it or flipping.
        Drawing never reads depth it didn't clear first, so this is safe.

        Does nothing unless the context supports glInvalidateFramebuffer.
        """

        cdef GLenum attachments[2]

        if not self.invalidate_depth_supported:
            return

        if self.current_fbo == self.default_fbo:

            # Ren'Py doesn't use stencil, and some drivers only skip storing a
            # packed depth-stencil buffer if both halves are invalidated. Buffers
            # the window doesn't have are ignored.
            if self.default_fbo == 0:
                attachments[0] = GL_DEPTH
                attachments[1] = GL_STENCIL
            else:
                attachments[0] = GL_DEPTH_ATTACHMENT
                attachments[1] = GL_STENCIL_ATTACHMENT

            glInvalidateFramebuffer(GL_FRAMEBUFFER, 2, attachments)

        elif self.current_fbo == self.texture_fbo:
            if self.texture_fbo_depth:
                attachments[0] = GL_DEPTH_ATTACHMENT
                glInvalidateFramebuffer(GL_FRAMEBUFFER, 1, attachments)

        # fbo or fbo_1px, which have depth_renderbuffer or depth_renderbuffer_1px attached. Both exist or neither.
        elif self.depth_renderbuffer:
            attachments[0] = GL_DEPTH_ATTACHMENT
            glInvalidateFramebuffer(GL_FRAMEBUFFER, 1, attachments)



    def init_fbo(GL2Draw self):
        """
        *Internal*
        Create the FBO.
        """

        # Determine the width and height of textures and the renderbuffer.
        cdef GLint max_renderbuffer_size
        cdef GLint max_texture_size

        # Store the default FBO.
        glGetIntegerv(GL_FRAMEBUFFER_BINDING, <GLint *> &self.default_fbo)
        self.current_fbo = self.default_fbo

        # Store the default RBO
        cdef GLuint default_renderbuffer
        glGetIntegerv(GL_RENDERBUFFER_BINDING, <GLint *> &default_renderbuffer)

        # Generate the framebuffer.
        glGenFramebuffers(1, &self.fbo)
        glGenFramebuffers(1, &self.fbo_1px)

        glGenRenderbuffers(1, &self.color_renderbuffer)
        glGenRenderbuffers(1, &self.color_renderbuffer_1px)

        if renpy.config.depth_size:
            glGenRenderbuffers(1, &self.depth_renderbuffer)
            glGenRenderbuffers(1, &self.depth_renderbuffer_1px)

        glGetIntegerv(GL_MAX_TEXTURE_SIZE, &max_texture_size)
        glGetIntegerv(GL_MAX_RENDERBUFFER_SIZE, &max_renderbuffer_size)

        max_texture_size = self.info["max_texture_size"] = max(max_texture_size, 1024)
        max_renderbuffer_size = max(max_renderbuffer_size, 1024)

        # The number of pixels of additional border, so we can load textures with
        # higher pitch.
        BORDER = 64

        width, height = renpy.config.max_texture_size

        width = max(self.virtual_size[0] + BORDER, self.drawable_size[0] + BORDER, width)
        width = min(width, max_texture_size, max_renderbuffer_size)
        height = max(self.virtual_size[1] + BORDER, self.drawable_size[1] + BORDER, height)
        height = min(height, max_texture_size, max_renderbuffer_size)

        if "RENPY_MAX_TEXTURE_SIZE" in os.environ:
            width = height = int(os.environ["RENPY_MAX_TEXTURE_SIZE"])

        renpy.display.log.write("Maximum texture size: %dx%d", width, height)

        self.texture_loader.max_texture_width = width
        self.texture_loader.max_texture_height = height

        # Full-size fbo.
        self.change_fbo(self.fbo)

        glBindRenderbuffer(GL_RENDERBUFFER, self.color_renderbuffer)
        glRenderbufferStorage(GL_RENDERBUFFER, GL_RGBA8, width, height)

        glFramebufferRenderbuffer(
            GL_FRAMEBUFFER,
            GL_COLOR_ATTACHMENT0,
            GL_RENDERBUFFER,
            self.color_renderbuffer)

        if renpy.config.depth_size:

            glBindRenderbuffer(GL_RENDERBUFFER, self.depth_renderbuffer)

            if self.gles:
                if renpy.config.depth_size >= 24:
                    glRenderbufferStorage(GL_RENDERBUFFER, GL_DEPTH_COMPONENT24, width, height)
                else:
                    glRenderbufferStorage(GL_RENDERBUFFER, GL_DEPTH_COMPONENT16, width, height)

            else:
                glRenderbufferStorage(GL_RENDERBUFFER, GL_DEPTH_COMPONENT, width, height)

            glFramebufferRenderbuffer(
                GL_FRAMEBUFFER,
                GL_DEPTH_ATTACHMENT,
                GL_RENDERBUFFER,
                self.depth_renderbuffer)

        # 1px fbo.
        self.change_fbo(self.fbo_1px)

        glBindRenderbuffer(GL_RENDERBUFFER, self.color_renderbuffer_1px)
        glRenderbufferStorage(GL_RENDERBUFFER, GL_RGBA8,  1, 1)

        glFramebufferRenderbuffer(
            GL_FRAMEBUFFER,
            GL_COLOR_ATTACHMENT0,
            GL_RENDERBUFFER,
            self.color_renderbuffer_1px)

        if renpy.config.depth_size:

            glBindRenderbuffer(GL_RENDERBUFFER, self.depth_renderbuffer_1px)

            if self.gles:
                if renpy.config.depth_size >= 24:
                    glRenderbufferStorage(GL_RENDERBUFFER, GL_DEPTH_COMPONENT24, 1, 1)
                else:
                    glRenderbufferStorage(GL_RENDERBUFFER, GL_DEPTH_COMPONENT16, 1, 1)

            else:
                glRenderbufferStorage(GL_RENDERBUFFER, GL_DEPTH_COMPONENT, 1, 1)

            glFramebufferRenderbuffer(
                GL_FRAMEBUFFER,
                GL_DEPTH_ATTACHMENT,
                GL_RENDERBUFFER,
                self.depth_renderbuffer_1px)

        # Probe whether textures can be drawn into directly, once per framebuffer setup.
        #
        # The probe texture is smaller than the full-size depth renderbuffer, as real targets are. GL 3 and
        # GLES 3 accept attachments of different sizes, but GLES 2, WebGL 1, and WebGL 2 report
        # GL_FRAMEBUFFER_INCOMPLETE_DIMENSIONS. So probe without depth, which is enough for surface loads, then
        # with depth, which mesh render-to-texture needs, and copy from draw.fbo where either fails.
        cdef GLuint probe_texture, previous_texture
        cdef GLenum status
        cdef GLenum depth_status = GL_FRAMEBUFFER_COMPLETE

        glGetIntegerv(GL_TEXTURE_BINDING_2D, <GLint *> &previous_texture)
        glGenTextures(1, &probe_texture)
        glBindTexture(GL_TEXTURE_2D, probe_texture)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR)
        glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, 1, 1, 0, GL_RGBA, GL_UNSIGNED_BYTE, NULL)

        glGenFramebuffers(1, &self.texture_fbo)

        self.change_fbo(self.texture_fbo)
        glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, probe_texture, 0)
        self.texture_fbo_depth = 0
        self.texture_fbo_depth_ok = False

        status = glCheckFramebufferStatus(GL_FRAMEBUFFER)

        if status == GL_FRAMEBUFFER_COMPLETE and self.depth_renderbuffer:
            glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_DEPTH_ATTACHMENT, GL_RENDERBUFFER, self.depth_renderbuffer)
            depth_status = glCheckFramebufferStatus(GL_FRAMEBUFFER)
            self.texture_fbo_depth_ok = (depth_status == GL_FRAMEBUFFER_COMPLETE)
            glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_DEPTH_ATTACHMENT, GL_RENDERBUFFER, 0)

        glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, 0, 0)
        glDeleteTextures(1, &probe_texture)
        glBindTexture(GL_TEXTURE_2D, previous_texture)

        if status != GL_FRAMEBUFFER_COMPLETE:
            glDeleteFramebuffers(1, &self.texture_fbo)
            self.texture_fbo = 0

            renpy.display.log.write("Render-to-texture: copying from a renderbuffer (status 0x%x).", status)

        elif not self.depth_renderbuffer:
            renpy.display.log.write("Render-to-texture: drawing into textures directly (no depth buffer).")

        elif self.texture_fbo_depth_ok:
            renpy.display.log.write("Render-to-texture: drawing into textures directly, with depth.")

        else:
            renpy.display.log.write(
                "Render-to-texture: drawing into textures directly without depth; "
                "copying for render-to-texture with depth (status 0x%x).", depth_status)

        glBindRenderbuffer(GL_RENDERBUFFER, default_renderbuffer)
        self.change_fbo(self.default_fbo)


    def quit_fbo(GL2Draw self):

        self.change_fbo(self.default_fbo)

        glDeleteFramebuffers(1, &self.texture_fbo)
        self.texture_fbo = 0
        self.texture_fbo_depth = 0
        self.texture_fbo_depth_ok = False

        # Full-size fbo.
        glDeleteFramebuffers(1, &self.fbo)
        glDeleteRenderbuffers(1, &self.color_renderbuffer)

        if renpy.config.depth_size:
            glDeleteRenderbuffers(1, &self.depth_renderbuffer)
            self.depth_renderbuffer = 0

        # 1px fbo.
        glDeleteFramebuffers(1, &self.fbo_1px)
        glDeleteRenderbuffers(1, &self.color_renderbuffer_1px)

        if renpy.config.depth_size:
            glDeleteRenderbuffers(1, &self.depth_renderbuffer_1px)


    def get_vsync(self):
        """
        Returns True if drawing is synchronized to the display's refresh.
        """

        return vsync != 0

    def can_block(self):
        """
        Returns True if we can block to wait for input, False if the screen
        needs to be immediately redrawn.
        """

        powersave = renpy.game.preferences.gl_powersave

        if not powersave:
            return False

        return not self.fast_redraw_frames

    def should_redraw(self, needs_redraw, first_pass, can_block):
        """
        Redraw whenever the screen needs it, but at least once every
        .2 seconds. We rely on VSYNC to slow down our maximum
        draw speed.
        """

        rv = False

        if needs_redraw:
            rv = True
        elif first_pass:
            rv = True

        # Handle fast redraw.
        if rv:
            self.fast_redraw_frames = renpy.config.fast_redraw_frames
        elif self.fast_redraw_frames > 0:
            self.fast_redraw_frames -= 1
            rv = True

        if time.time() > self.last_redraw_time + self.redraw_period:
            rv = True

        # Store the redraw time.
        if rv or (not can_block):
            self.last_redraw_time = time.time()
            return True
        else:
            return False

    def mutated_surface(self, surf):
        return

    def load_texture(self, surf, transient=False, properties={}):
        """
        Loads a texture into memory.
        """

        return self.texture_loader.load_surface(surf, properties)

    def ready_one_texture(self):
        """
        Call from the main thread to make a single texture ready.
        """

        if self.texture_loader is None:
            return False

        return self.texture_loader.ready_one_texture()

    def solid_texture(self, w, h, color):
        """
        Returns a texture that represents a solid color.
        """

        mesh = Mesh3.rectangle(0, 0, w, h)

        a = color[3] / 255.0
        r = a * color[0] / 255.0
        g = a * color[1] / 255.0
        b = a * color[2] / 255.0

        color = (r, g, b, a)

        return GL2Model((w, h), mesh, ("renpy.solid", ), { "u_renpy_solid_color" : color })

    def flip(self):
        """
        Called to flip the screen after it's drawn.
        """

        renpy.plog(1, "flip")

        try:
            pygame.display.flip()
        except pygame.error as e:
            renpy.display.log.write("Flip failed %r", e)
            renpy.game.interface.display_reset = True


    def draw_screen(self, render_tree, flip=True, screenshot=False):
        """
        Draws the screen.
        """

        renpy.plog(1, "start draw_screen")

        self.state_cache.buffer_frame += 1
        drain_dead_buffers(self.state_cache)

        if renpy.display.video.fullscreen:
            surf = renpy.display.video.render_movie("movie", self.virtual_size[0], self.virtual_size[1])
        else:
            surf = render_tree

        if surf is None:
            return

        texture_transform = MatrixStack([1, 0, 0, 1])

        # Load all the textures and RTTs.
        self.load_all_textures(surf, texture_transform)

        # Switch to the right FBO, and the right viewport.
        if screenshot:
            self.change_fbo(self.fbo)
        else:
            self.change_fbo(self.default_fbo)

        # Set up the viewport.
        if screenshot:
            x = 0
            y = 0
            w = surf.width * self.draw_per_virt
            h = surf.height * self.draw_per_virt
        else:
            x, y, w, h = self.drawable_viewport

        glViewport(x, y, w, h)

        # Clear the screen.
        clear_r, clear_g, clear_b = renpy.color.Color(renpy.config.gl_clear_color).rgb
        glClearColor(clear_r, clear_g, clear_b, 0.0 if screenshot else 1.0)
        if screenshot:
            clear_color_buffer(0, 0, <int> w, <int> h)
        else:
            glClear(GL_COLOR_BUFFER_BIT)

        # Project the child from virtual space to the screen space.
        cdef Matrix transform
        if screenshot:
            transform = Matrix.cscreen_projection(surf.width, surf.height)
        else:
            transform = Matrix.cscreen_projection(self.virtual_size[0], self.virtual_size[1])

        # Set up the default modes.
        glEnable(GL_BLEND)

        # Use the context to draw the render tree.
        draw_render(surf, w, h, transform, self.state_cache)

        self.invalidate_depth()

        if flip:
            self.flip()
            self.texture_loader.cleanup()

    def load_all_textures(self, what, MatrixStack reverse):
        """
        This loads all textures from the surface tree before drawing to
        the actual framebuffer. This is responsible for walking the
        surface tree, and loading framebuffers and texture.

        `reverse`
             A MatrixStack that transforms from the model space to the drawable space. This is used to determine the
             size of the textures to create when rendering to a texture, in some cases. It includes the offsets
             children are drawn at, so a perspective projection can find how far a mesh is from the camera, but
             clipping and other effects of drawing are ignored.

        Each Render walked is marked loaded, and its uses_depth field set to whether drawing it enables the depth
        test, as compute_render_depth decides.
        """

        if isinstance(what, pygame.Surface):
            what = self.load_texture(what)
            self.load_all_textures(what, reverse)
            return

        if isinstance(what, GL2Model):
            what.load()
            return

        # what is a Render.

        cdef Render r = what
        cdef GL2Model model
        cdef int i
        cdef MatrixStack outer
        cdef MatrixStack child_reverse

        if r.loaded:
            return

        r.loaded = True

        # The stack for the coordinates of r, and the stack for the coordinates of its children.
        outer = reverse

        if r.reverse is not None:
            reverse = reverse.get_child().inplace_multiply(r.reverse)

        # Load the child textures.
        # This needs to be outside of r.mesh, as it handles all uniform texture loading,
        # even if uniforms isn't used.

        for c in r.children:
            cx = c[1]
            cy = c[2]

            if cx or cy:
                # Like draw_render, offset the child before applying r.reverse. Under a perspective camera,
                # the offset can change how far the child is from the camera, and so how much it's scaled.
                child_reverse = reverse.get_child()
                child_reverse.ctake(outer)
                child_reverse.inplace_offset(cx, cy)

                if r.reverse is not None:
                    child_reverse.inplace_multiply(r.reverse)

                self.load_all_textures(c[0], child_reverse)

            else:
                self.load_all_textures(c[0], reverse)

        # If we have a mesh (or mesh=True), create the GL2Model.
        if r.mesh:

            if (r.mesh is True) and (not r.children):
                r.uses_depth = compute_render_depth(r)
                return

            oversample = self.estimate_mesh_scale(r, reverse)

            if oversample is None:
                # Part of the mesh is behind the camera, so it may be scaled up without limit.
                oversample = renpy.config.mesh_oversample

            elif r.properties is not None:
                oversample *= r.properties.get("mesh_oversample_scale", 1.0)

            oversample = max(1.0, min(oversample, renpy.config.mesh_oversample))

            if (r.properties is not None) and not r.properties.get("mesh_oversample", True):
                oversample = 1.0

            # The children are rendered before the uniforms, so a render that is both a child
            # and a uniform shares the child's oversampled texture.
            textures = [
                self.render_to_texture(c[0], properties=r.properties, oversample=oversample)
                for c in r.children
            ]

            if not r.uniforms:
                uniforms = None

            elif r.uniforms_has_render:

                uniforms = dict()

                for k, v in r.uniforms.items():
                    if isinstance(v, Render):
                        self.load_all_textures(v, reverse)
                        uniforms[k] = ctex = self.render_to_texture(v, properties=r.properties, oversample=None)
                        uniforms.setdefault(k + "_res", (ctex.texture_width, ctex.texture_height))
                        uniforms.setdefault(k + "_OP_virtual_size", (v.width, v.height))
                    else:
                        uniforms[k] = v
            else:
                uniforms = r.uniforms

            model = r.cached_model = GL2Model(
                (r.width, r.height),
                None,
                r.shaders,
                uniforms)

            for i, texture in enumerate(textures):
                model.set_texture(i, texture)

            if r.mesh is True:
                tex = model.get_texture(0)
                if tex.width == model.width and tex.height == model.height:
                    model.mesh = tex.mesh
                else:
                    # Otherwise, we need to use a mesh.
                    model.mesh = renpy.gl2.gl2mesh2.Mesh2.texture_rectangle(
                        0, 0, r.width, r.height,
                        0, 0, 1, 1)
            else:
                model.mesh = r.mesh

            r.cached_model.properties = r.properties

        elif r.uniforms_has_render:
            for v in r.uniforms.values():
                if isinstance(v, Render):
                    self.load_all_textures(v, reverse)
                    self.render_to_texture(v, properties=r.properties, oversample=None)

        # The children are loaded, and cached_model is set if r draws one, so this reads the stored flags.
        r.uses_depth = compute_render_depth(r)

    def estimate_mesh_scale(self, Render r, Matrix reverse):
        """
        Returns how much the mesh of `r` is scaled up when drawn, used to choose how much to oversample its texture.
        `reverse` transforms the mesh's coordinates, which are the coordinates of the children of `r`, to the screen.

        The scale is the derivative of the projected position along (1, 1), the largest at the four corners of `r`.
        For an affine matrix it's the same everywhere: the scale and rotation of the matrix, without its offset. A
        perspective projection also has to be divided by w, or the distance of the camera would count as scaling,
        and a mesh tilted towards the camera is scaled more at one end than the other.

        Returns None if a corner is behind the camera.
        """

        # When w doesn't depend on x and y, as for an affine matrix or a mesh facing a perspective camera, the
        # scale is the same everywhere on the mesh.
        if reverse.wdx == 0 and reverse.wdy == 0:
            if reverse.wdw <= 0:
                return None

            dx, dy = reverse.transform(1, 1, 0, 0)
            return math.hypot(dx, dy) / math.hypot(1, 1) / reverse.wdw

        forward = None

        if r.reverse is not None:
            forward = r.forward if r.forward is not None else r.reverse.inverse()

        dx, dy, _, dw = reverse.transform(1, 1, 0, 0, components=4)

        rv = 0.0

        for x, y in ((0, 0), (r.width, 0), (0, r.height), (r.width, r.height)):
            mx, my, mz, mw = x, y, 0.0, 1.0

            if forward is not None:
                mx, my, mz, mw = forward.transform(x, y, 0.0, 1.0, components=4)

                if mw <= 0:
                    return None

                mx /= mw
                my /= mw
                mz /= mw
                mw = 1.0

            px, py, _, pw = reverse.transform(mx, my, mz, mw, components=4)

            if pw <= 0:
                return None

            tx = (dx * pw - px * dw) / (pw * pw)
            ty = (dy * pw - py * dw) / (pw * pw)

            rv = max(rv, math.hypot(tx, ty) / math.hypot(1, 1))

        return rv

    def create_cropped_texture(self, Render what, rect, properties, double oversample):
        """
        Renders the part of `what` inside `rect` to a texture, as requested by the crop_texture property of
        `what`. `rect` is an (x, y, width, height) rectangle in the coordinates of `what`. `properties` and
        `oversample` are as for render_to_texture.

        The rectangle is grown outwards to whole texels of the texture, plus a texel of transparent padding, so the
        texels are in the same place whatever the rectangle is, and a crop that changes from frame to frame doesn't
        change how `what` is sampled. What `what` draws is still clipped to its own bounds.

        The to_crop field of the texture is set to (x offset, y offset, x scale, y scale), so that a texture
        coordinate uv for all of `what` becomes offset + uv * scale in the cropped texture.
        """

        x, y, w, h = rect

        # The number of texels per unit of `what`, as render_to_texture will compute it.
        sx = oversample
        sy = oversample

        if properties.get("drawable_resolution", True):
            sx *= self.virt_to_draw.xdx
            sy *= self.virt_to_draw.ydy

        # A texture larger than the maximum size would be shrunk to fit, by an amount that depends on the
        # rectangle. Instead, lower the oversample so that all of `what` fits, with texels to spare for
        # growing the rectangle.
        max_width = self.texture_loader.max_texture_width - 2
        max_height = self.texture_loader.max_texture_height - 2

        texture_oversample = oversample

        if what.width * sx > max_width or what.height * sy > max_height:
            factor = min(max_width / (what.width * sx), max_height / (what.height * sy))
            texture_oversample *= factor
            sx *= factor
            sy *= factor

        # Grow the rectangle by a texel, so the texels at its edge are transparent even when a texel is larger
        # than any padding in the rectangle, as shaders may not sample past the edge.
        left = max(0, math.floor(x * sx) - 1) / sx
        top = max(0, math.floor(y * sy) - 1) / sy
        right = (math.ceil((x + w) * sx) + 1) / sx
        bottom = (math.ceil((y + h) * sy) + 1) / sy

        cropped = Render(right - left, bottom - top)
        cropped.xclipping = True
        cropped.yclipping = True

        # Growing the rectangle can take it past the edge of `what`, which must still clip what it draws.
        if right > what.width or bottom > what.height:
            clipped = Render(what.width - left, what.height - top)
            clipped.xclipping = True
            clipped.yclipping = True
            clipped.subpixel_blit(what, (-left, -top))
            cropped.blit(clipped, (0, 0))
        else:
            cropped.subpixel_blit(what, (-left, -top))

        rv = self.texture_loader.render_to_texture(cropped, properties, texture_oversample)

        # Cache the texture under the oversample that was requested, even if it was lowered to fit.
        rv.render_oversample = oversample

        cw = right - left
        ch = bottom - top
        rv.to_crop = (-left / cw, -top / ch, what.width / cw, what.height / ch)

        return rv

    def render_to_texture(self, what, alpha=True, properties={}, oversample=1.0):
        """
        Renders `what` to a texture. The texture will have the drawable
        size of `what`, multiplied by `oversample`.

        The texture is cached on `what`, and returned again when the same oversample,
        within OVERSAMPLE_TOLERANCE, is requested. A request for a different oversample
        renders `what` again, and the new texture replaces the cached one.

        If `oversample` is None, a cached texture is returned whatever its oversample,
        and `what` is rendered without oversampling if there isn't one. This is used for
        renders passed as uniforms, so a render that is also the child of a mesh shares
        the mesh's texture.
        """

        if properties is None:
            properties = {}
            need_mipmap = False
        else:
            need_mipmap = properties.get("mipmap", False)

        if isinstance(what, pygame.Surface):
            what = self.load_texture(what)

            texture_transform = MatrixStack([1, 0, 0, 1])
            self.load_all_textures(what, texture_transform)

        if isinstance(what, Texture):
            if need_mipmap:
                what.add_mipmap()
            return what

        cached = what.cached_texture

        if cached is not None:

            # A texture that wasn't rendered from `what`, like a loaded image, has no oversample
            # and is always used. (This may also be a Render, for an image loaded as tiles.)
            cached_oversample = getattr(cached, "render_oversample", None)

            # The oversample is computed from single-precision matrices, so it varies slightly
            # between frames when the mesh rotates. Treat nearly equal values as the same.
            if (
                (oversample is None)
                or (cached_oversample is None)
                or (abs(cached_oversample - oversample) < OVERSAMPLE_TOLERANCE)
            ):
                if need_mipmap:
                    cached.add_mipmap()
                return cached

        if oversample is None:
            oversample = 1.0

        crop = what.properties.get("crop_texture", None) if isinstance(what, Render) and what.properties else None

        if crop is not None:
            rv = self.create_cropped_texture(what, crop, properties, oversample)
        else:
            rv = self.texture_loader.render_to_texture(what, properties, oversample)

        what.cached_texture = rv

        return rv

    def is_pixel_opaque(self, what):
        """
        Returns true if the pixel is not 100% transparent.

        `what`
            A 1x1 Render.
        """

        # Load all the textures and RTTs.

        texture_transform = MatrixStack([1, 0, 0, 1])
        self.load_all_textures(what, texture_transform)

        # Switch to the right FBO, and the right viewport.
        self.change_fbo(self.fbo_1px)

        # Set up the viewport.
        glViewport(0, 0, 1, 1)

        # Clear the screen.
        glClearColor(0.0, 0.0, 0.0, 0.0)
        glClear(GL_COLOR_BUFFER_BIT)

        # Project the child from virtual space to the screen space.
        cdef Matrix transform
        transform = renpy.display.render.IDENTITY
        transform = Matrix.cscreen_projection(1, 1)

        # Set up the default modes.
        glEnable(GL_BLEND)

        # Use the context to draw the surface tree.
        draw_render(what, 1, 1, transform, self.state_cache)

        self.invalidate_depth()

        cdef unsigned char pixel[4]
        glReadPixels(0, 0, 1, 1, GL_RGBA, GL_UNSIGNED_BYTE, pixel)

        return pixel[3]


    def translate_point(self, x, y):
        """
        Translates (x, y) from physical to virtual coordinates.
        """

        # Screen sizes.
        pw, ph = self.physical_size
        vw, vh = self.virtual_size
        vx, vy, vbw, vbh = self.virtual_box

        # Translate to fractional screen.
        x = 1.0 * x / pw
        y = 1.0 * y / ph

        # Translate to virtual size.
        x = vx + vbw * x
        y = vy + vbh * y

        x = int(x)
        y = int(y)

        return x, y

    def untranslate_point(self, x, y):
        """
        Untranslates (x, y) from virtual to physical coordinates.
        """

        # Screen sizes.
        pw, ph = self.physical_size
        vx, vy, vbw, vbh = self.virtual_box

        # Translate from virtual to fractional screen.
        x = ( x - vx ) / vbw
        y = ( y - vy ) / vbh

        # Translate from fractional screen to physical.
        x = x * pw
        y = y * ph

        x = int(x)
        y = int(y)

        return x, y

    def mouse_event(self, ev):
        x, y = getattr(ev, 'pos', pygame.mouse.get_pos())
        return self.translate_point(x, y)

    def get_mouse_pos(self):
        x, y = pygame.mouse.get_pos()
        return self.translate_point(x, y)

    def set_mouse_pos(self, x, y):
        x, y = self.untranslate_point(x, y)
        pygame.mouse.set_pos([x, y])

    def screenshot(self, render_tree):
        cdef unsigned char *pixels
        cdef SDL_Surface *surf

        cdef unsigned char *raw_pixels
        cdef unsigned char *rpp
        cdef int x, y, pitch

        if render_tree is not None:
            sw = render_tree.width * self.draw_per_virt
            sh = render_tree.height * self.draw_per_virt
        else:
            sw, sh = self.drawable_size

        full = renpy.display.pgrender.surface_unscaled((sw, sh), True)
        surf = (<Surface> full).sdl_surface

        # Create an array that can hold densely-packed pixels.
        raw_pixels = <unsigned char *> malloc(surf.w * surf.h * 4)

        # Draw the last screen to the back buffer.
        if render_tree is not None:
            self.draw_screen(render_tree, flip=False, screenshot=True)
            glFinish()

        # Read the pixels.
        glReadPixels(
            0,
            0,
            surf.w,
            surf.h,
            GL_RGBA,
            GL_UNSIGNED_BYTE,
            raw_pixels)

        # Copy the pixels from raw_pixels to the surface.
        pixels = <unsigned char *> surf.pixels
        pitch = surf.pitch
        rpp = raw_pixels

        cdef unsigned char r
        cdef unsigned char g
        cdef unsigned char b
        cdef unsigned char a

        with nogil:
            for y in range(surf.h):
                for x in range(surf.w):
                    r = rpp[x * 4 + 0]
                    g = rpp[x * 4 + 1]
                    b = rpp[x * 4 + 2]
                    a = rpp[x * 4 + 3]

                    if 0 < a < 255:
                        r = r * 255 // a
                        g = g * 255 // a
                        b = b * 255 // a

                    pixels[x * 4 + 0] = r
                    pixels[x * 4 + 1] = g
                    pixels[x * 4 + 2] = b
                    pixels[x * 4 + 3] = a

                pixels += pitch
                rpp += surf.w * 4

        free(raw_pixels)

        rv = renpy.display.pgrender.flip_unscaled(full, False, True)

        return rv

    def kill_textures(self):
        """
        Called when the caches holding textures have been emptied. Deletes the textures that were freed, including
        the pool of render-to-texture textures kept for reuse, and drops the textures queued to load ahead of time,
        which load when they're drawn instead.
        """

        if self.texture_loader is not None:
            self.texture_loader.dequeue_textures()
            self.texture_loader.cleanup(flush=True)

    def event_peek_sleep(self):
        pass

    def get_physical_size(self):
        x, y = self.physical_size

        x = int(x / self.dpi_scale)
        y = int(y / self.dpi_scale)

        return (x, y)

BIG_PIXELS = 65536 # Chosen to be bigger than any reasonable screen size, to limit

current_cull_face: Literal["ccw",  "cw", None] = None
"The current setting of the cull face."

current_invert_front_face: bool = False
"""
Should the front face be inverted? This is used to make the front face work properly when rendering to
texture, with a flipped y axis.
"""

def set_cull_face(cull_face):
    """
    Sets the cull face.
    """

    global current_cull_face

    current_cull_face = cull_face

    # Cull face is in Ren'Py's coordinate system, which is inverted from OpenGL's,
    # and so when CW is selectes here we choose ccw, and vice-versa.

    if cull_face == "cw":
        glEnable(GL_CULL_FACE)
        glCullFace(GL_BACK)

        if not current_invert_front_face:
            glFrontFace(GL_CCW)
        else:
            glFrontFace(GL_CW)

    elif cull_face == "ccw":
        glEnable(GL_CULL_FACE)
        glCullFace(GL_BACK)

        if not current_invert_front_face:
            glFrontFace(GL_CW)
        else:
            glFrontFace(GL_CCW)

    else:
        glDisable(GL_CULL_FACE)
        glCullFace(GL_BACK)


cdef class GL2DrawingContext:
    """
    This is an object that represents the state of the GL rendering
    system. It's responsible for walking the tree of Renders and
    TextureMeshes, updating its state as appropriate. When it hits
    a node where drawing is involved, it's responsible for issuing
    the appropriate draw calls to OpenGL, using the saved state.
    """

    def __init__(self):
        # Most initialization is done in draw_render, below.
        self.projection_matrix = Matrix(None)
        self.view_matrix = Matrix(None)
        self.projectionview_matrix = Matrix(None)
        self.model_matrix = Matrix(None)

    cdef GL2DrawingContext child_context(self):
        """
        Returns the child GL2DrawingContext, with its fields and matrices
        having the same values as this GL2DrawingContex.
        """

        cdef GL2DrawingContext rv

        rv = self._child_context
        if rv is None:
            rv = GL2DrawingContext()
            self._child_context = rv

        rv.width = self.width
        rv.height = self.height
        rv.debug = self.debug
        rv.state_cache = self.state_cache

        rv.projection_matrix.ctake(self.projection_matrix)
        rv.view_matrix.ctake(self.view_matrix)
        rv.projectionview_matrix.ctake(self.projectionview_matrix)
        rv.model_matrix.ctake(self.model_matrix)

        rv.clip_polygon = self.clip_polygon

        rv.shaders = self.shaders
        rv.uniforms = self.uniforms
        rv.properties = self.properties

        rv.pixel_perfect = self.pixel_perfect
        rv.has_depth = self.has_depth
        rv.cull_face = self.cull_face
        rv.pixels_per_unit = self.pixels_per_unit

        return rv

    cdef dict merge_properties(self, dict old, dict child):
        """
        Merges the child properties into the old properties,
        returning new properties.
        """

        rv = dict(old)

        if not child:
            return rv

        rv.update(child)

        rv.pop("depth", None)
        rv.pop("pixel_perfect", None)
        return rv

    cpdef void merge_uniforms(self, dict uniforms):
        """
        Merges the child uniforms into the current uniforms.
        """

        if not self.uniforms:
            self.uniforms = uniforms
            return

        cdef dict config_merge = renpy.config.merge_uniforms

        self.uniforms = dict(self.uniforms)

        # When config.merge_uniforms is empty (the default), a plain update avoids the per-key membership tests.
        if not config_merge:
            self.uniforms.update(uniforms)

            return

        for k, v in uniforms.items():
            if (k in self.uniforms) and (k in config_merge):
                self.uniforms[k] = config_merge[k](self.uniforms[k], v)
            else:
                self.uniforms[k] = v

    cdef void correct_pixel_perfect(self):
        """
        Computes an offset for the projection transform such that the (0, 0) pixel
        is aligned with a drawable pixel.
        """

        cdef float halfwidth
        cdef float halfheight

        cdef float sx, sy, sz, sw

        halfwidth = self.width / 2.0
        halfheight = self.height / 2.0

        if halfwidth == 0.0 or halfheight == 0.0:
            return

        sx = self.model_matrix.xdw
        sy = self.model_matrix.ydw
        sz = self.model_matrix.zdw
        sw = self.model_matrix.wdw

        # Apply the view and projection matrices in one step using the premultiplied projectionview matrix.
        self.projectionview_matrix.transform4(&sx, &sy, &sz, &sw, sx, sy, sz, sw)

        sx = roundf(sx * 10000) / 10000
        sy = roundf(sy * 10000) / 10000

        sx = sx * halfwidth + halfwidth
        sy = sy * halfheight + halfheight

        cdef float xoff = roundf(sx) - sx
        cdef float yoff = roundf(sy) - sy

        self.projection_matrix.inplace_reverse_offset(xoff / halfwidth, yoff / halfheight)
        self.projectionview_matrix.ctake(self.projection_matrix)
        self.projectionview_matrix.inplace_multiply(self.view_matrix)

    cdef object draw_model(self, model):

        cdef GL2Draw gl2draw = renpy.display.draw
        cdef Mesh mesh = model.mesh

        # Handle cull_face.
        if self.cull_face is not current_cull_face:
            set_cull_face(self.cull_face)

        # If a clip polygon is in place, clip the mesh with it.
        if self.clip_polygon is not None:

            if model.reverse is not IDENTITY:
                self.clip_polygon = self.clip_polygon.multiply_matrix(model.forward)

            mesh = mesh.get_cropped_mesh(self.clip_polygon)

        if not mesh.triangles:
            return

        if model.properties:
            self.properties = self.merge_properties(self.properties, model.properties)

        if model.reverse is not IDENTITY:
            self.model_matrix.inplace_multiply(model.reverse)

        # This needs the shaders from before the model's are added, to find which instances the model creates.
        if model.uniforms:
            self.merge_uniforms(localize_uniforms(model.uniforms, self.shaders, model.shaders))

        if model.shaders:
            if self.shaders:
                self.shaders = self.shaders + model.shaders
            else:
                self.shaders = model.shaders

        if self.debug:
            import renpy.gl2.gl2debug as gl2debug
            gl2debug.geometry(mesh, self.view_matrix * self.model_matrix, 1, 1)

        cdef Program program = gl2draw.shader_cache.get(self.shaders)

        program.draw(self, model, mesh)

    cdef void set_text_rect(self, Render r):
        """
        Sets the text rect.
        """

        cdef:
            int wvirt
            int hvirt

            float x0
            float y0
            float x1
            float y1

            float xmin
            float xmax
            float ymin
            float ymax

            Matrix tovirt

        wvirt, hvirt = renpy.display.draw.virtual_size

        tovirt = Matrix.cscreen_projection(wvirt, hvirt).inverse() * self.projection_matrix * self.view_matrix * self.model_matrix

        x0, y0 = tovirt.transform(0, 0)
        x1, y1 = tovirt.transform(r.width, r.height)

        xmin = min(x0, x1)
        xmax = max(x0, x1)
        ymin = min(y0, y1)
        ymax = max(y0, y1)

        renpy.display.interface.text_rect = (xmin, ymin, xmax - xmin, ymax - ymin)

    cdef object draw_one(self, what):
        """
        This is responsible for walking the surface tree, and drawing any
        GL2Models, Renders, and Surfaces it encounters.

        `transform`
            The matrix that transforms texture space into drawable space.

        `clip_polygon`
            The polygon used to clip children, if known.

        `shaders`
            A tuple giving the shaders to use.

        `uniforms`
            A dictionary of uniforms.

        `properties`
            Various properties that control how things are drawn, that are updated
            and passed to the shader.
        """

        cdef GL2DrawingContext ctx
        cdef Polygon new_clip_polygon
        cdef bint has_reverse = False
        cdef bint has_depth = False

        if what.__class__ is not Render:

            if isinstance(what, GL2Model):
                ctx = self.child_context()
                ctx.draw_model(what)
                return

            if isinstance(what, pygame.Surface):
                what = (<GL2Draw> renpy.display.draw).load_texture(what)

        cdef Render r = what

        if r.text_input:
            # Allocate memory with a call price.
            self.set_text_rect(r)

        # Handle clipping.
        if (r.xclipping or r.yclipping):
            new_clip_polygon = Polygon.rectangle(
                0 if r.xclipping else -BIG_PIXELS,
                0 if r.yclipping else -BIG_PIXELS,
                r.width if r.xclipping else BIG_PIXELS,
                r.height if r.yclipping else BIG_PIXELS)

            if self.clip_polygon is not None:
                self.clip_polygon = new_clip_polygon.intersect(self.clip_polygon)
                if self.clip_polygon is None:
                    return
            else:
                self.clip_polygon = new_clip_polygon

        has_reverse = (r.reverse is not None) and (r.reverse is not IDENTITY)
        has_depth = False

        if r.properties:

            self.properties = self.merge_properties(self.properties, r.properties)

            if r.properties.get("pixel_perfect", False) and self.pixel_perfect:
                self.correct_pixel_perfect()
                self.pixel_perfect = False

            has_depth = not self.has_depth and r.properties.get("depth", False)

            if has_depth:
                glClear(GL_DEPTH_BUFFER_BIT)
                glEnable(GL_DEPTH_TEST)
                glDepthFunc(GL_LEQUAL)

                self.has_depth = True

            cull_face = r.properties.get("cull_face", False)
            if cull_face is not False:
                self.cull_face = cull_face

        if has_reverse:
            self.pixel_perfect = False

        # A cached model has the same shaders and uniforms as r, and draw_model adds both. Adding the shaders here as
        # well would make repeatable shader parts run twice.
        if r.cached_model is not None:
            if not has_reverse: # fast path: with no reverse transform, the model can be drawn directly
                self.draw_model(r.cached_model)
            else:
                ctx = self.child_context()

                ctx.model_matrix.inplace_multiply(r.reverse)

                if r.matrix_kind == MATRIX_PROJECTION:
                    ctx.projection_matrix.inplace_multiply(ctx.view_matrix)
                    ctx.projection_matrix.inplace_multiply(ctx.model_matrix)

                    ctx.view_matrix.ctake(IDENTITY)
                    ctx.model_matrix.ctake(IDENTITY)

                    ctx.projectionview_matrix.ctake(ctx.projection_matrix)

                elif r.matrix_kind == MATRIX_VIEW:
                    ctx.view_matrix.inplace_multiply(ctx.model_matrix)
                    ctx.model_matrix.ctake(IDENTITY)

                    ctx.projectionview_matrix.ctake(ctx.projection_matrix)
                    ctx.projectionview_matrix.inplace_multiply(ctx.view_matrix)

                if ctx.clip_polygon is not None:
                    ctx.clip_polygon = ctx.clip_polygon.multiply_matrix(r.forward)

                ctx.draw_model(r.cached_model)

        else:
            # This needs the shaders from before r's are added, to find which instances r creates.
            if r.uniforms:
                self.merge_uniforms(localize_uniforms(r.uniforms, self.shaders, r.shaders))

            if r.shaders is not None:
                if self.shaders:
                    self.shaders = self.shaders + r.shaders
                else:
                    self.shaders = r.shaders

            children = r.children

            for child, cx, cy, focus, main in children:
                ctx = self.child_context()

                if (cx or cy):
                    if type(cx) is not int:
                        ctx.pixel_perfect = False

                    ctx.model_matrix.inplace_offset(cx, cy)

                    if ctx.clip_polygon is not None:
                        ctx.clip_polygon = ctx.clip_polygon.offset(-cx, -cy)

                if has_reverse:
                    ctx.model_matrix.inplace_multiply(r.reverse)

                    if r.matrix_kind == MATRIX_PROJECTION:
                        ctx.projection_matrix.inplace_multiply(ctx.view_matrix)
                        ctx.projection_matrix.inplace_multiply(ctx.model_matrix)

                        ctx.view_matrix.ctake(IDENTITY)
                        ctx.model_matrix.ctake(IDENTITY)

                        ctx.projectionview_matrix.ctake(ctx.projection_matrix)

                    elif r.matrix_kind == MATRIX_VIEW:
                        ctx.view_matrix.inplace_multiply(ctx.model_matrix)
                        ctx.model_matrix.ctake(IDENTITY)

                        ctx.projectionview_matrix.ctake(ctx.projection_matrix)
                        ctx.projectionview_matrix.inplace_multiply(ctx.view_matrix)

                    if ctx.clip_polygon is not None:
                        ctx.clip_polygon = ctx.clip_polygon.multiply_matrix(r.forward)

                ctx.draw_one(child)

        if has_depth:
            glDisable(GL_DEPTH_TEST)

            self.has_depth = False

        return 0


# The root of allocated linked list of GL2DrawingContexts.
root_context = GL2DrawingContext()


cdef bint compute_render_depth(Render r):
    """
    Returns true if drawing `r` enables the depth test. This must follow GL2DrawingContext.draw_one, which enables it
    for a Render with the depth property, and draws the children of a Render only if it has no cached_model. (The
    children of a Render with a model were drawn into its textures, and drawing a model never enables depth.)
    """

    if r.properties and r.properties.get("depth", False):
        return True

    if r.cached_model is not None:
        return False

    for c in r.children:
        if render_uses_depth(c[0]):
            return True

    return False


def render_uses_depth(what):
    """
    Returns true if drawing `what` enables the depth test, so a texture it's rendered into needs a depth buffer.

    A Render walked by GL2Draw.load_all_textures uses the flag stored then. One that wasn't, like a Render passed to
    Render.render_to_texture or the wrapper that crops a texture, is walked now, without storing the result. Surfaces,
    models, and textures never enable depth.
    """

    if not isinstance(what, Render):
        return False

    cdef Render r = what

    if r.loaded:
        return r.uses_depth

    return compute_render_depth(r)


def draw_render(what, int drawable_width, int drawable_height, Matrix projection, GLStateCache state_cache, invert_front_face: bool = False):
    """
    Renders `what` to the current OpenGL context.

    `what`
        The object to draw. This is usually a Render, but can be a
        GL2Model or a Surface.

    `drawable_width`
        The width of the drawable area, in pixels.

    `drawable_height`
        The height of the drawable area, in pixels.

    `projection`
        The projection matrix to use to transform from view space
        to the viewport.

    `state_cache`
        The GL2Draw's GLStateCache, used to avoid redundant GL state
        changes during this render pass.

    `invert_front_face`
        If True, the front face is inverted, so that if "cw" is requested, "ccw" is used,
        and vice versa. Used when rendering to a texture.
    """

    global current_invert_front_face

    current_invert_front_face = invert_front_face
    set_cull_face(None)

    # Reset the GL state cache at the start of each render pass.
    state_cache.reset()

    cdef GL2DrawingContext ctx = root_context

    ctx.width = drawable_width
    ctx.height = drawable_height
    ctx.debug = False

    # The projection maps the width of the render to the two units of clip space, which span drawable_width pixels.
    ctx.pixels_per_unit = abs(projection.xdx) * drawable_width / 2.0
    ctx.state_cache = state_cache

    ctx.projection_matrix.ctake(projection)
    ctx.view_matrix.ctake(IDENTITY)
    ctx.projectionview_matrix.ctake(projection)
    ctx.model_matrix.ctake(IDENTITY)

    ctx.shaders = ()
    ctx.uniforms = { }
    ctx.properties = { }

    ctx.clip_polygon = None
    ctx.pixel_perfect = True

    if renpy.config.nearest_neighbor:
        ctx.properties["texture_scaling"] = "nearest"

    ctx.draw_one(what)

    # Restore the GL state to Ren'Py's defaults after the render pass.
    state_cache.set_blend(GL_FUNC_ADD, GL_FUNC_ADD, GL_ONE, GL_ONE_MINUS_SRC_ALPHA, GL_ONE, GL_ONE_MINUS_SRC_ALPHA)
    state_cache.set_color_mask(True, True, True, True)

    # Disable all vertex attrib arrays.
    state_cache.sync_attrib_arrays(0)

    while ctx is not None:
        ctx.uniforms = None
        ctx.properties = None

        ctx = ctx._child_context



# A set of uniforms that are defined by Ren'Py, and shouldn't be set in ATL.
standard_uniforms = { "u_transform", "u_projection", "u_view", "u_projectionview", "u_model", "u_time", "u_random", "u_drawable_size", "u_pixels_per_unit" }


_types = """
standard_uniforms : set[str]
"""
