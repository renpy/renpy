#@PydevCodeAnalysisIgnore
#cython: profile=False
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

DEF ANGLE = False


from renpy.pygame.sdl cimport *
from renpy.pygame.surface cimport Surface

from libc.stdlib cimport malloc, free
from libc.string cimport memcpy
from cpython.pycapsule cimport PyCapsule_GetPointer, PyCapsule_IsValid

import sys
import time
import collections
import weakref
import math

import renpy
from renpy.uguu.gl cimport *
from renpy.gl2.gl2draw cimport GL2Draw, clear_color_buffer

from renpy.gl2.gl2mesh cimport Mesh
from renpy.gl2.gl2mesh2 cimport Mesh2
from renpy.gl2.gl2model cimport GL2Model

from renpy.display.matrix cimport Matrix
from renpy.gl2.gl2statecache cimport GLStateCache

cdef extern from "ffmedia.h":
    ctypedef struct MediaVideoYUV:
        int width
        int height
        unsigned char *y
        unsigned char *uv
        int full_range
        int bt709

# This has different names in GL and GLES, but the same value.
cdef GLenum RGBA8 = 0x8058

# An extension here,
cdef GLenum TEXTURE_MAX_ANISOTROPY_EXT = 0x84FE
cdef GLenum MAX_TEXTURE_MAX_ANISOTROPY_EXT = 0x84FF

# Texture swizzle parameters (GL 3.3 / GLES 3.0).
cdef GLenum TEXTURE_SWIZZLE_R = 0x8E42
cdef GLenum TEXTURE_SWIZZLE_G = 0x8E43
cdef GLenum TEXTURE_SWIZZLE_B = 0x8E44
cdef GLenum TEXTURE_SWIZZLE_A = 0x8E45

cdef enum:
    # At or below this area, switching framebuffer attachments can cost more than copying.
    RTT_COPY_THRESHOLD_PIXELS = 128 * 128

    # A pooled render-to-texture texture that hasn't been reused after this many cleanups (frames) is deleted.
    RTT_POOL_FRAMES = 2

    # The pool holds at most this many full-screen, mipmapped textures' worth of bytes.
    RTT_POOL_SCREENS = 4

def rtt_storage_bytes(key):
    """
    Returns the bytes of storage a render-to-texture texture with the
    rtt_pool `key` uses. Unlike the size counted in total_texture_size, which
    is the size of the texture's child in virtual pixels, this is the size of
    the texture in drawable pixels.
    """

    width, height, max_level = key

    rv = width * height
    level = 0

    # Count the mipmap levels as allocate_texture allocates them.
    while level < max_level and (width != 1 or height != 1):
        width = max(width >> 1, 1)
        height = max(height >> 1, 1)
        level += 1
        rv += width * height

    return rv * 4

################################################################################

cdef class TextureLoader:

    def __init__(TextureLoader self, GL2Draw draw):
        self.allocated = set()
        self.free_list = [ ]
        self.total_texture_size = 0
        self.rtt_pool = { }
        self.rtt_free_list = [ ]
        self.rtt_pool_bytes = 0
        self.rtt_flush_pending = False
        self.texture_load_queue = weakref.WeakSet()
        self.draw = draw

    def init(self):
        """
        Prepares this loader to load textures into the current context. This is
        called after the context is created, and after each full reset. It
        keeps track of existing textures, which new_context forgets if the
        context was replaced.
        """

        self.ftl_program = self.draw.shader_cache.get(("renpy.ftl",))

        self.max_anisotropy = 1.0
        glGetFloatv(MAX_TEXTURE_MAX_ANISOTROPY_EXT, &self.max_anisotropy)

    def new_context(self):
        """
        Called right after the OpenGL context has been replaced, once the
        textures that could be freed have been deleted in the old context.

        Forgets the texture numbers of the old context without deleting them, as
        the old textures are gone and their numbers may name textures in the new
        context.
        """

        self.generation += 1

        self.allocated = set()
        self.free_list = [ ]
        self.total_texture_size = 0
        self.rtt_pool = { }
        self.rtt_free_list = [ ]
        self.rtt_pool_bytes = 0
        self.rtt_flush_pending = False

        self.dequeue_textures()

    def dequeue_textures(self):
        """
        Empties the queue of textures to load ahead of time. A texture still
        waiting to be loaded is loaded when it's drawn instead.
        """

        self.texture_load_queue = weakref.WeakSet()

    def quit(self):
        """
        Gets rid of this TextureLoader.
        """

        cdef GLuint texnums[1]

        for texture_number in self.allocated:
            texnums[0] = texture_number
            glDeleteTextures(1, texnums)

        self.allocated = set()

    def get_texture_size(self):
        """
        Returns the amount of memory locked up in textures.
        """

        return self.total_texture_size, len(self.allocated)

    def load_one_surface(self, surf, bl, bt, br, bb, properties):
        """
        Converts a surface into a texture.
        """

        size = surf.get_size()

        rv = Texture(size, self)
        rv.from_surface(surf, properties)

        if bl or bt or br or bb:

            rv.bl = bl
            rv.bt = bt
            rv.br = br
            rv.bb = bb

            w, h = size

            pw = w - bl - br
            ph = h - bt - bb

            if (w and h):

                mesh = Mesh2.texture_rectangle(
                    0.0, 0.0, pw, ph,
                    1.0 * bl / w, 1.0 * bt / h, 1.0 - 1.0 * br / w, 1.0 - 1.0 * bb / h)
            else:
                mesh = Mesh2.texture_rectangle(
                    0.0, 0.0, pw, ph,
                    0.0, 0.0, 0.0, 0.0)


            old_rv = rv
            rv = GL2Model((pw, ph), mesh, ("renpy.texture",) )
            rv.set_texture(0, old_rv)

        return rv

    def texture_axis(self, length, limit, border):
        """
        Splits `length` up into multiple textures.

        This returns a series of (offset, width, left/top border, right/bottom border) tuples.
        """

        if length <= limit:
            return [ (0, length, 0, 0) ]

        elif length <= 2 * (limit - border):

            right = length // 2
            left = length - right

            return [ (0, left, 0, border), (left, right, border, 0) ]

        else:
            tiles = math.ceil(1.0 * length / (limit - 2 * border))
            tile_length = length / tiles
            tiles = int(tiles)

            rv = [ ]

            for i in range(tiles):
                start = int(i * tile_length)
                end = int((i + 1) * tile_length)

                if i > 0:
                    left = border
                else:
                    left = 0

                if i < tiles - 1:
                    right = border
                else:
                    right = 0

                rv.append((start, end - start, left, right))

        return rv


    def load_surface(self, surf, properties):
        border = 1

        size = surf.get_size()
        w, h = size

        if (w <= self.max_texture_width) and (h <= self.max_texture_height):
            return self.load_one_surface(surf, 0, 0, 0, 0, properties)

        htiles = self.texture_axis(w, self.max_texture_width, border)
        vtiles = self.texture_axis(h, self.max_texture_height, border)

        rv = renpy.display.render.Render(w, h)

        for ty, th, bt, bb in vtiles:
            for tx, tw, bl, br in htiles:
                ss = surf.subsurface((tx - bl, ty - bt, tw + bl + br, th + bt + bb))
                t = self.load_one_surface(ss, bl, bt, br, bb, properties)
                rv.blit(t, (tx, ty))

        return rv

    def render_to_texture(self, what, properties, oversample=1.0):
        """
        Renders `what` to a texture.
        """

        rv = Texture(what.get_size(), self)
        rv.from_render(what, properties, oversample)
        return rv


    def cleanup(self, flush=False):
        """
        This is called once per frame, to free textures that are no longer used.

        Freed render-to-texture textures go into rtt_pool, to be drawn into
        again by later frames, while the pool has room. Pooled textures that
        haven't been reused for RTT_POOL_FRAMES cleanups are deleted, as is the
        whole pool if `flush` is true.

        With no OpenGL context current, the deletions couldn't take effect, so
        the textures stay queued: they're deleted once the context is current
        again, or forgotten by new_context if it was replaced. A flush
        requested then happens at the next cleanup.
        """

        if (self.free_list or self.rtt_free_list or self.rtt_pool) and SDL_GL_GetCurrentContext() == NULL:
            self.rtt_flush_pending = self.rtt_flush_pending or flush
            return

        flush = flush or self.rtt_flush_pending
        self.rtt_flush_pending = False

        self.cleanup_count += 1

        # Expire pooled textures that weren't reused.
        for key in list(self.rtt_pool):
            entries = self.rtt_pool[key]
            kept = [ ]

            for entry in entries:
                number, size, pooled = entry

                if flush or self.cleanup_count - pooled >= RTT_POOL_FRAMES:
                    self.delete_texture(number)
                    self.rtt_pool_bytes -= rtt_storage_bytes(key)
                    self.total_texture_size -= size
                else:
                    kept.append(entry)

            if kept:
                self.rtt_pool[key] = kept
            else:
                del self.rtt_pool[key]

        for texture_number in self.free_list:
            self.delete_texture(texture_number)

        self.free_list = [ ]

        # Pool freed render-to-texture textures, while they fit.
        limit = self.rtt_pool_limit()

        for number, key, size in self.rtt_free_list:
            storage = rtt_storage_bytes(key)

            if flush or self.rtt_pool_bytes + storage > limit:
                self.delete_texture(number)
                continue

            self.rtt_pool.setdefault(key, [ ]).append((number, size, self.cleanup_count))
            self.rtt_pool_bytes += storage
            self.total_texture_size += size

        self.rtt_free_list = [ ]

    def rtt_pool_limit(self):
        """
        Returns the most bytes of storage rtt_pool may hold: RTT_POOL_SCREENS
        mipmapped textures the size of the drawable area.
        """

        w, h = self.draw.drawable_size or (0, 0)
        return int(RTT_POOL_SCREENS * w * h * 4 * 1.34)

    cdef void delete_texture(self, GLuint number):
        """
        Deletes the texture `number`, and stops tracking it as allocated.
        """

        cdef GLuint texnums[1]

        texnums[0] = number
        glDeleteTextures(1, texnums)

        if number not in self.allocated and number:
            print("Leaking texture:", number)

        self.allocated.discard(number)

    cdef GLuint take_pooled_texture(self, object key):
        """
        Removes a texture from rtt_pool that was allocated with `key`, and
        returns its number, or 0 if there is none. Its size is removed from
        total_texture_size, as allocating it again adds it back.
        """

        entries = self.rtt_pool.get(key)

        if not entries:
            return 0

        number, size, pooled = entries.pop()

        if not entries:
            del self.rtt_pool[key]

        self.rtt_pool_bytes -= rtt_storage_bytes(key)
        self.total_texture_size -= size

        return number


    def ready_one_texture(self):
        """
        Called by GL2Draw to implement ready_one_texture.
        """

        while True:

            try:
                tex = self.texture_load_queue.pop()
            except KeyError:
                return False

            if not tex.loaded:
                tex.load()
                return True

        return False

cdef class GLTexture(GL2Model):
    """
    This class represents an OpenGL texture that needs to be loaded by
    Ren'Py. It's responsible for handling deferred loading of textures,
    and using the Python reference counting system to free textures that
    are no longer required.
    """

    def __init__(GLTexture self, size, TextureLoader loader, generate=False):

        cdef unsigned char *pixels
        cdef unsigned char *data
        cdef unsigned char *p
        cdef GLuint number

        width, height = size

        GL2Model.__init__(self, size, None, ("renpy.texture",), None)

        # The number of the OpenGL texture this texture object
        # represents.
        self.number = 0

        # True if the texture has been loaded into OpenGL, False otherwise.
        self.loaded = False

        # Used for loading surfaces.
        self.surface = None

        # The oversample this was rendered at, when created by from_render.
        self.render_oversample = None

        # How to transform texture coordinates into this texture, if it was cropped.
        self.to_crop = (0.0, 0.0, 1.0, 1.0)

        # Update the loader.
        self.loader = loader

        # Borders.
        self.bl = 0
        self.bt = 0
        self.br = 0
        self.bb = 0

        # States used by gl2unfiorm.
        self.wrap_s = GL_CLAMP_TO_EDGE
        self.wrap_r = GL_CLAMP_TO_EDGE
        self.wrap_t = GL_CLAMP_TO_EDGE
        self.anisotropy = loader.max_anisotropy
        self.mag_filter = GL_LINEAR
        self.min_filter = GL_LINEAR
        self.default_mag_filter = GL_LINEAR
        self.default_min_filter = GL_LINEAR

        if renpy.emscripten and generate:
            # Generate a texture name to access video frames for web
            glGenTextures(1, &number)
            self.set_number(number)
            self.loaded = True
            self.mesh = Mesh2.texture_rectangle(
                0.0, 0.0, width, height,
                0.0, 0.0, 1.0, 1.0,
                )
            self.properties = {
                "mipmap" : self.should_have_mipmaps({}),
                }

    def should_have_mipmaps(GLTexture self, properties):
        """
        Returns true if this texture has mipmaps (or will have mipmaps
        when it's loaded).
        """

        rv = properties.get("mipmap", renpy.config.mipmap)

        if rv == "auto":
            rv = renpy.display.draw.auto_mipmap

        return rv

    cdef bint has_mipmaps(self):
        return self.properties["mipmap"]

    def get_number(GLTexture self):
        return self.number if renpy.emscripten else None

    def from_surface(GLTexture self, surface, properties):
        """
        Called to indicate this texture should be loaded from a surface.
        """

        self.surface = surface
        self.properties = dict(properties)
        self.properties["mipmap"] = self.should_have_mipmaps(properties)

        self.mesh = Mesh2.texture_rectangle(
            0.0, 0.0, self.width, self.height,
            0.0, 0.0, 1.0, 1.0,
            )

        self.loader.texture_load_queue.add(self)

    cdef bint from_yuv_plane_pointer(GLTexture self, const unsigned char *data, int width, int height, GLenum format, bint mipmap):
        """Uploads one tightly packed 8-bit video plane as a 2D texture."""

        cdef GLuint texture
        cdef bint two_components = (format == GL_LUMINANCE_ALPHA)

        glGenTextures(1, &texture)
        glBindTexture(GL_TEXTURE_2D, texture)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE)

        if self.loader.draw.state_cache.core_profile:
            glTexParameteri(GL_TEXTURE_2D, TEXTURE_SWIZZLE_R, GL_RED)
            glTexParameteri(GL_TEXTURE_2D, TEXTURE_SWIZZLE_G, GL_RED)
            glTexParameteri(GL_TEXTURE_2D, TEXTURE_SWIZZLE_B, GL_RED)
            glTexParameteri(GL_TEXTURE_2D, TEXTURE_SWIZZLE_A, GL_GREEN if two_components else GL_ONE)

            format = GL_RG if two_components else GL_RED

        glPixelStorei(GL_UNPACK_ALIGNMENT, 1)
        glPixelStorei(GL_UNPACK_ROW_LENGTH, 0)
        glTexImage2D(GL_TEXTURE_2D, 0, format, width, height, 0, format, GL_UNSIGNED_BYTE, data)
        glPixelStorei(GL_UNPACK_ALIGNMENT, 4)

        self.set_number(texture)
        self.width = width
        self.height = height
        self.texture_width = width
        self.texture_height = height
        self.properties = {
            "mipmap": mipmap,
            "movie_yuv": True,
            "movie_yuv_components": 2 if two_components else 1,
        }
        self.mesh = Mesh2.texture_rectangle(0.0, 0.0, width, height, 0.0, 0.0, 1.0, 1.0)
        texture_size = width * height * self.properties["movie_yuv_components"]
        if mipmap:
            texture_size = int(texture_size * 1.34)
        self.loader.total_texture_size += texture_size

        self.mipmap_texture(texture, width, height, self.properties)
        if mipmap:
            self.min_filter = GL_LINEAR_MIPMAP_NEAREST
            self.default_min_filter = self.min_filter
            glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, self.min_filter)

        self.loaded = True
        self.surface = None
        return True

    def from_render(GLTexture self, what, properties, oversample=1.0):
        """
        This renders `what` to this texture.
        """

        self.properties = {
            "mipmap" : self.should_have_mipmaps(properties),
            "pixel_perfect" : properties.get("pixel_perfect", False),
            }

        self.render_oversample = oversample

        cw, ch = size = what.get_size()

        loader = self.loader
        draw = self.loader.draw

        # The visible size of the texture.

        drawable = properties.get("drawable_resolution", True)

        if drawable:

            tw, th = draw.virt_to_draw.transform(cw * oversample, ch * oversample)

            tw = round(tw)
            th = round(th)

        else:

            tw = cw = round(cw * oversample)
            th = ch = round(ch * oversample)

        tw = min(tw, loader.max_texture_width)
        th = min(th, loader.max_texture_height)

        tw = max(tw, 1)
        th = max(th, 1)

        cw = max(cw, 1)
        ch = max(ch, 1)

        self.mesh = Mesh2.texture_rectangle(
            0.0, 0.0, cw, ch,
            0.0, 0.0, 1.0, 1.0,
            )

        cdef GLuint premultiplied

        # Project the child from virtual space to the screen space.
        cdef Matrix transform
        transform = Matrix.ctexture_projection(cw, ch)

        cdef GLuint previous_fbo = draw.current_fbo
        # A depth buffer is attached only if `what` enables the depth test, so other renders can be drawn into the
        # texture directly where the driver can't attach depth beside it.
        cdef GLuint depth = draw.depth_renderbuffer if renpy.gl2.gl2draw.render_uses_depth(what) else 0
        cdef bint direct = self.can_render_directly(tw, th, depth)

        # Reuse a freed texture of the same size and mipmap levels, as drawing into a new texture can cost more
        # than drawing or copying the child.
        max_level = renpy.config.max_mipmap_level if self.has_mipmaps() else 0
        rtt_pool_key = (tw, th, max_level)

        premultiplied = self.loader.take_pooled_texture(rtt_pool_key)
        cdef bint reused = premultiplied != 0

        if not reused:
            glGenTextures(1, &premultiplied)

        texture_size = 0

        try:
            # Level zero is always defined, as the copy path copies into it.
            texture_size = self.allocate_texture(premultiplied, tw, th, properties, True, not reused)
            self.bind_render_target(premultiplied, direct, depth)

            # Set up the viewport.
            glViewport(0, 0, tw, th)

            # Clear the target.
            glClearColor(0.0, 0.0, 0.0, 0.0)
            clear_color_buffer(0, 0, tw, th)

            # Set up the default modes.
            glEnable(GL_BLEND)

            renpy.gl2.gl2draw.draw_render(what, tw, th, transform, draw.state_cache, invert_front_face=True)

            (<GL2Draw> draw).invalidate_depth()

            self.finish_render_target(premultiplied, direct)

            self.mipmap_texture(premultiplied, tw, th, properties)

            self.set_number(premultiplied)
            self.rtt_pool_key = rtt_pool_key
            self.loaded = True
        finally:
            if not self.loaded:
                glDeleteTextures(1, &premultiplied)

                # A pooled texture was still tracked as allocated.
                self.loader.allocated.discard(premultiplied)
                self.loader.total_texture_size -= texture_size

                draw.change_fbo(previous_fbo)


    def __repr__(self):
        return "<GLTexture {}x{} {}>".format(self.width, self.height, self.number)

    def load_gltexture(GLTexture self):
        """
        Loads this texture. When it's loaded, number and generation are set,
        and the texture is ready to use.
        """

        self.load_surface_texture(True)

    def load_gltexture_premultiplied(GLTexture self):
        """
        Loads this texture. When it's loaded, number and generation are set,
        and the texture is ready to use.
        """

        self.load_surface_texture(False)

    cdef void load_surface_texture(self, bint premultiply):
        """
        Uploads the surface given to from_surface, and frees it.

        If `premultiply` is true, the surface's pixels are uploaded to a
        temporary texture, and drawn into this texture to premultiply their
        alpha. Large textures are drawn into directly, smaller ones are drawn
        into fbo and copied, as can_render_directly decides. Otherwise, the
        surface is already premultiplied, and is uploaded into this texture.

        If uploading fails, the texture and its size accounting are released,
        the previous framebuffer is restored, and the exception propagates.
        """

        if self.loaded:
            return

        cdef GL2Draw draw = self.loader.draw
        cdef GLuint previous_fbo = draw.current_fbo
        cdef SDL_Surface *s = self.surface.sdl_surface
        cdef GLuint texture
        cdef GLuint pixel_buffer = 0
        cdef void *pixels = s.pixels
        cdef GLuint source = 0
        cdef GLStateCache sc = draw.state_cache
        cdef bint direct = False

        texture_size = 0
        glGenTextures(1, &texture)

        try:
            glActiveTexture(GL_TEXTURE0)

            # Empty surfaces have no pixels to upload and cannot be attached to an FBO.
            if premultiply and s.w and s.h:

                # Premultiplying draws without depth, so this can draw into the texture directly even where
                # render-to-texture with depth has to copy.
                direct = self.can_render_directly(self.width, self.height, 0)

                # Level zero is defined either way, as the copy path copies into it.
                texture_size = self.allocate_texture(texture, self.width, self.height, self.properties, True)
                self.bind_render_target(texture, direct, 0)

                glGenTextures(1, &source)
                glBindTexture(GL_TEXTURE_2D, source)

                glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST)
                glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST)
                glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE)
                glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE)
            else:
                texture_size = self.allocate_texture(texture, self.width, self.height, self.properties, not (s.w and s.h))

            if s.w and s.h:

                # Use a pixel buffer to create a texture.
                # Why use a Pixel Buffer? Apart from potentially being faster, this
                # works around a bug in Samsung android devices running Android 11,
                # where glTexImage2D doesn't seem to work when the pixels are not
                # aligned.

                # But it doesn't seem to work with ANGLE or emscripten, so we avoid using PBOs when
                # angle is in use.

                if not renpy.emscripten and not draw.angle:
                    glGenBuffers(1, &pixel_buffer)
                    glBindBuffer(GL_PIXEL_UNPACK_BUFFER, pixel_buffer)
                    glBufferData(GL_PIXEL_UNPACK_BUFFER, s.h * s.pitch, pixels, GL_STREAM_DRAW)

                    pixels = NULL

                glPixelStorei(GL_UNPACK_ROW_LENGTH, s.pitch // 4)
                glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, s.w, s.h, 0, GL_RGBA, GL_UNSIGNED_BYTE, pixels)

                if pixel_buffer:
                    glDeleteBuffers(1, &pixel_buffer)

            if source:
                mesh = Mesh2.texture_rectangle(-1.0, -1.0, 1.0, 1.0, 0.0, 0.0, 1.0, 1.0)

                glViewport(0, 0, self.width, self.height)
                glEnable(GL_BLEND)

                sc.set_blend(GL_FUNC_ADD, GL_FUNC_ADD, GL_SRC_ALPHA, GL_ZERO, GL_ONE, GL_ZERO)

                self.loader.ftl_program.draw_ftl(sc, source, mesh)
                draw.invalidate_depth()
                self.finish_render_target(texture, direct)

            self.mipmap_texture(texture, self.width, self.height, self.properties)
            self.set_number(texture)
            self.loaded = True
            self.surface = None
        finally:
            if source:
                glDeleteTextures(1, &source)

            if not self.loaded:
                glDeleteTextures(1, &texture)

                self.loader.total_texture_size -= texture_size

                draw.change_fbo(previous_fbo)

    cdef bint can_render_directly(self, int width, int height, GLuint depth):
        """
        Returns true if a `width` x `height` texture should be attached to
        texture_fbo and drawn into directly, with the `depth` renderbuffer (or
        none, if zero) attached beside it. Otherwise, it should be drawn into
        fbo and copied.

        Small textures are copied, as switching attachments costs more than
        copying them. Textures drawn with depth, which only renders that enable
        the depth test need, are copied where the driver can't attach depth
        beside a smaller texture (GLES 2 and WebGL).
        """

        cdef GL2Draw draw = self.loader.draw

        if not draw.texture_fbo:
            return False

        if <size_t> width * height <= RTT_COPY_THRESHOLD_PIXELS:
            return False

        if depth and not draw.texture_fbo_depth_ok:
            return False

        return True

    cdef void bind_render_target(self, GLuint texture, bint direct, GLuint depth):
        """
        Makes the framebuffer that draws into `texture` current. `texture` must
        already be allocated, with level zero defined.

        If `direct` is true, `texture` is attached to texture_fbo, with the
        `depth` renderbuffer (or none, if zero) beside it. Otherwise, fbo is
        made current, and finish_render_target copies from it.
        """

        cdef GL2Draw draw = self.loader.draw

        if direct:
            draw.change_fbo(draw.texture_fbo)
            glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, texture, 0)

            if draw.texture_fbo_depth != depth:
                glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_DEPTH_ATTACHMENT, GL_RENDERBUFFER, depth)
                draw.texture_fbo_depth = depth
        else:
            draw.change_fbo(draw.fbo)

    cdef void finish_render_target(self, GLuint texture, bint direct):
        """
        Finishes drawing into `texture`, after bind_render_target and drawing.
        `direct` must be the value given to bind_render_target.

        If `direct` is true, this detaches `texture` from texture_fbo, so its
        mipmaps can be generated. Otherwise, this copies the drawn pixels from
        fbo into level zero of `texture`, which must already be allocated.
        Either way, texture_fbo is left with no texture attached.
        """

        if direct:
            glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, 0, 0)
        else:
            glBindTexture(GL_TEXTURE_2D, texture)
            glCopyTexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, 0, 0, self.texture_width, self.texture_height)

    def allocate_texture(GLTexture self, GLuint tex, int tw, int th, properties={}, bint allocate_base=True, bint allocate_storage=True):
        """
        Allocates the VRAM required to store `tex`, which is a `tw` x `th`
        texture, including all mipmap levels, and leaves `tex` bound. Adds the
        texture's size to the loader's total, and returns that size, so a
        caller that fails can subtract it again.

        If `allocate_base` is false and the texture has no mipmaps, level zero
        is left undefined, for a caller that defines it with an upload. A
        texture that will be drawn into needs `allocate_base`.

        If `allocate_storage` is false, `tex` already has storage of this size
        and these mipmap levels, as a pooled texture does, so only its
        parameters are set.
        """

        # It's not 100% clear why we need this function, but it does seem to
        # significantly speed things up on my GeForce GTX 1060 3GB/PCIe/SSE2.
        # Going from a single to multiple mipmap levels takes ~9ms when loading
        # each mipmap, while allocating the space first reduces that to ~1ms.

        glBindTexture(GL_TEXTURE_2D, tex)

        max_level = renpy.config.max_mipmap_level

        if not self.has_mipmaps():
            max_level = 0

        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAX_LEVEL, max_level)

        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR)

        if max_level:
            self.min_filter = GL_LINEAR_MIPMAP_NEAREST
        else:
            self.min_filter = GL_LINEAR

        self.default_min_filter = self.min_filter

        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, self.min_filter)

        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE)

        if self.loader.max_anisotropy > 1.0:
            glTexParameterf(GL_TEXTURE_2D, TEXTURE_MAX_ANISOTROPY_EXT, self.loader.max_anisotropy)

        # Store the texture size that was loaded.
        self.texture_width = tw
        self.texture_height = th

        cdef int level = 0

        # Allocate mipmapped textures from level zero up to avoid driver reallocations.
        if allocate_storage and (allocate_base or max_level):
            glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, tw, th, 0, GL_RGBA, GL_UNSIGNED_BYTE, NULL)

        while allocate_storage and level < max_level and (tw != 1 or th != 1):
            tw = max(tw >> 1, 1)
            th = max(th >> 1, 1)
            level += 1
            glTexImage2D(GL_TEXTURE_2D, level, GL_RGBA, tw, th, 0, GL_RGBA, GL_UNSIGNED_BYTE, NULL)

        if self.has_mipmaps():
            texture_size = int(self.width * self.height * 4 * 1.34)
        else:
            texture_size = int(self.width * self.height * 4)

        self.loader.total_texture_size += texture_size

        return texture_size

    def mipmap_texture(GLTexture self, GLuint tex, int tw, int th, properties={}):
        """
        Generate the mipmaps for a texture.
        """

        cdef GLuint level = renpy.config.max_mipmap_level

        if not self.has_mipmaps():
            level = 0

        glBindTexture(GL_TEXTURE_2D, tex)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAX_LEVEL, level)

        if level == 0:
            return

        if tw == 0 or th == 0:
            return

        if not self.loader.draw.state_cache.core_profile:
            glHint(GL_GENERATE_MIPMAP_HINT, GL_NICEST)

        glGenerateMipmap(GL_TEXTURE_2D)

    def add_mipmap(self):
        """
        Adds a mipmap to this texture, if it doesn't exist.
        """

        if self.properties["mipmap"]:
            return

        self.properties["mipmap"] = True
        self.loader.total_texture_size += int(self.width * self.height * 4 * .34)

        # Its storage no longer matches its pool key, so delete it when it's freed.
        self.rtt_pool_key = None

        # This leaves the texture selected.
        self.mipmap_texture(self.number, self.width, self.height, self.properties)

        self.min_filter = GL_LINEAR_MIPMAP_NEAREST
        self.default_min_filter = self.min_filter
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, self.min_filter)

    cdef void set_number(GLTexture self, GLuint number):
        """
        Records `number` as the OpenGL texture this object represents, created
        in the loader's current generation.
        """

        self.number = number
        self.generation = self.loader.generation
        self.loader.allocated.add(number)

    def __del__(self):
        try:
            # A texture from an old context was forgotten by new_context, and
            # its number may now name a texture in the new context.
            if self.loaded and self.generation == self.loader.generation:

                if self.properties.get("movie_yuv", False):
                    texture_size = self.width * self.height * self.properties["movie_yuv_components"]
                    if self.has_mipmaps():
                        texture_size = int(texture_size * 1.34)
                elif self.has_mipmaps():
                    texture_size = int(self.width * self.height * 4 * 1.34)
                else:
                    texture_size = int(self.width * self.height * 4)

                self.loader.total_texture_size -= texture_size

                # A render-to-texture texture may be pooled and drawn into again.
                if self.rtt_pool_key is not None:
                    self.loader.rtt_free_list.append((self.number, self.rtt_pool_key, texture_size))
                else:
                    self.loader.free_list.append(self.number)
        except (TypeError, AttributeError):
            pass # Let's not error on shutdown.

    def load(self):

        if self.properties.get("premultiplied", False):
            self.load_gltexture_premultiplied()
        else:
            self.load_gltexture()

    cpdef subsurface(self, rect):
        rv = GL2Model.subsurface(self, rect)
        if rv is not self:
            rv.set_texture(0, self)
        return rv

    cpdef GL2Model get_texture(self, int i):
        """
        Returns the texture at index `i`.
        """

        if i == 0:
            return self
        else:
            raise IndexError("GLTexture.get_texture: index out of range")

class Texture(GLTexture):
    """
    Use a Python class to make  sure __del__ works.
    """

    pass


yuv_rgb_uniform_cache = {}

def yuv_rgb_uniforms(bint full_range, bint bt709):
    """
    Returns (matrix, offset) mapping a raw (y, u, v) sample, chroma biased
    by +0.5, directly to rgb.
    """

    rv = yuv_rgb_uniform_cache.get((full_range, bt709))

    if rv is not None:
        return rv

    if bt709: # Rec. 709 used for high definition.
        rows = ((1.0, 0.0, 1.5748), (1.0, -0.187324, -0.468124), (1.0, 1.8556, 0.0))
    else: # Rec. 601 used for standard definition.
        rows = ((1.0, 0.0, 1.402), (1.0, -0.344136, -0.714136), (1.0, 1.772, 0.0))

    if full_range:
        luma_scale = 1.0
        chroma_scale = 1.0
        luma_offset = 0.0
    else: # Studio swing puts luma in 16-235 and chroma in 16-240, of 0-255.
        luma_scale = 255.0 / 219.0
        chroma_scale = 255.0 / 224.0
        luma_offset = -16.0 / 255.0 * luma_scale

    chroma_offset = -0.5 * chroma_scale

    elements = [ ]
    offset = [ ]

    for r in rows:
        elements.extend((r[0] * luma_scale, r[1] * chroma_scale, r[2] * chroma_scale))
        offset.append(r[0] * luma_offset + (r[1] + r[2]) * chroma_offset)

    rv = (Matrix(elements), tuple(offset))
    yuv_rgb_uniform_cache[(full_range, bt709)] = rv

    return rv


def load_yuv420_frame(frame, mipmap=False):
    """Creates a two-plane model whose fragment shader performs YUV conversion."""

    cdef MediaVideoYUV *video_frame
    cdef int width
    cdef int height
    cdef int chroma_width
    cdef int chroma_height
    cdef GLTexture y_texture
    cdef GLTexture uv_texture

    if not PyCapsule_IsValid(frame, b"renpy.videoyuv"):
        return None

    video_frame = <MediaVideoYUV *> PyCapsule_GetPointer(frame, b"renpy.videoyuv")
    if video_frame == NULL:
        return None

    width = video_frame.width
    height = video_frame.height
    chroma_width = (width + 1) // 2
    chroma_height = (height + 1) // 2

    loader = renpy.display.draw.texture_loader
    y_texture = Texture((width, height), loader)
    uv_texture = Texture((chroma_width, chroma_height), loader)

    if not y_texture.from_yuv_plane_pointer(video_frame.y, width, height, GL_LUMINANCE, mipmap):
        return None

    if not uv_texture.from_yuv_plane_pointer(video_frame.uv, chroma_width, chroma_height, GL_LUMINANCE_ALPHA, mipmap):
        return None

    matrix, offset = yuv_rgb_uniforms(video_frame.full_range, video_frame.bt709)

    mesh = Mesh2.texture_rectangle(0.0, 0.0, width, height, 0.0, 0.0, 1.0, 1.0)
    model = GL2Model(
        (width, height),
        mesh,
        ("renpy.movie_yuv",),
        {
            "u_movie_yuv_matrix": matrix,
            "u_movie_yuv_offset": offset,
        },
    )
    model.set_texture(0, y_texture)
    model.set_texture(1, uv_texture)
    return model
