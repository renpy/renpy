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

from renpy.uguu.gl cimport *
from renpy.gl2.gl2shader cimport Program
from renpy.gl2.gl2model cimport GL2Model
from renpy.gl2.gl2draw cimport GL2Draw
from renpy.pygame.surface cimport Surface

cdef class TextureLoader:

    # The draw object associated with this TextureLoader
    cdef GL2Draw draw

    # All the texture number currently allocated by this loader.
    cdef readonly set allocated

    # A list of texture numbers that need to be freed.
    cdef readonly list free_list

    # Increases each time the OpenGL context is replaced. A texture
    # is only freed if it was created in the current generation, so a texture
    # that outlives its context can't delete a texture in the new one.
    cdef public unsigned long long generation

    # The total size (in bytes) of all the textures that have been allocated
    # but not deallocated.
    cdef readonly object total_texture_size

    # The program used for fast texture loading
    cdef Program ftl_program

    # The queue of textures that need to be loaded.
    cdef object texture_load_queue

    # The maximum size of a texture.
    cdef public GLint max_texture_width
    cdef public GLint max_texture_height

    cdef public GLfloat max_anisotropy

    # Render-to-texture textures that were freed, kept to be drawn into again
    # instead of being deleted, as creating and deleting render targets is
    # expensive on some drivers. Maps a (width, height, max_level) key to a
    # list of (number, size, cleanup_count) entries, where size is the number
    # of bytes counted in total_texture_size, and cleanup_count is the value
    # of cleanup_count when the texture was pooled. Pooled textures stay in
    # allocated.
    cdef readonly dict rtt_pool

    # Render-to-texture textures freed since the last cleanup, as
    # (number, key, size) tuples. Cleanup pools them, or deletes them.
    cdef readonly list rtt_free_list

    # The bytes of storage the textures in rtt_pool use, at their size in
    # drawable pixels. This limits the pool, while total_texture_size counts
    # textures at their size in virtual pixels.
    cdef readonly object rtt_pool_bytes

    # True if a cleanup asked to flush the pool while no OpenGL context was
    # current, so the next cleanup with one does.
    cdef bint rtt_flush_pending

    # The number of times cleanup has run, used to expire pooled textures.
    cdef readonly unsigned long long cleanup_count

    cdef GLuint take_pooled_texture(self, object key)

    cdef void delete_texture(self, GLuint number)


cdef class GLTexture(GL2Model):

    # The number of the texture in OpenGL.
    cdef public unsigned int number

    # Has this texture been loaded yet?
    cdef public bint loaded

    # The loader generation the texture number was created in.
    cdef public unsigned long long generation

    # If we are doing in-place loading, this is the data that's used for
    # that.
    cdef Surface surface

    # The TextureLoader.rtt_pool key this texture returns to when it's freed,
    # or None if it's deleted instead.
    cdef public object rtt_pool_key

    # The texture loader associated with this texture.
    cdef TextureLoader loader

    cdef void set_number(GLTexture self, GLuint number)

    # The width and height of the texture. (Which may be a different size
    # than the model, if the texture is being rendered in the drawable
    # space.
    cdef public int texture_width
    cdef public int texture_height

    # The oversample this texture was rendered at, if it was created by rendering a Render to a
    # texture. None for other textures, such as loaded images.
    cdef public object render_oversample

    # An (x offset, y offset, x scale, y scale) tuple that transforms a texture coordinate uv for the Render
    # this texture was rendered from into one for this texture, as offset + uv * scale. This is (0, 0, 1, 1)
    # unless the texture was cropped with the crop_texture property.
    cdef public object to_crop

    # Borders
    cdef public int bl
    cdef public int bt
    cdef public int br
    cdef public int bb

    # The last texture states set in gl2uniform.
    cdef public GLint wrap_s
    cdef public GLint wrap_t
    cdef public GLint wrap_r
    cdef public GLfloat anisotropy

    cdef public GLint mag_filter
    cdef public GLint min_filter
    cdef public GLint default_mag_filter
    cdef public GLint default_min_filter

    cdef bint can_render_directly(self, int width, int height, GLuint depth)

    cdef void bind_render_target(self, GLuint texture, bint direct, GLuint depth)

    cdef void finish_render_target(self, GLuint texture, bint direct)

    cdef void load_surface_texture(self, bint premultiply)

    cdef bint has_mipmaps(self)

    cdef bint from_yuv_plane_pointer(self, const unsigned char *data, int width, int height, GLenum format, bint mipmap)

    cpdef subsurface(GLTexture self, t)

    cpdef GL2Model get_texture(self, int i)
