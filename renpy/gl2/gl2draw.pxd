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

from renpy.display.matrix cimport Matrix, Matrix2D
cimport renpy.display.render as render
from renpy.gl2.gl2texture cimport TextureLoader
from renpy.gl2.gl2polygon cimport Polygon
from renpy.gl2.gl2statecache cimport GLStateCache
from renpy.display.render cimport Render

from renpy.uguu.gl cimport *

cdef void clear_color_buffer(int x, int y, int width, int height) noexcept nogil

cdef class GL2Draw:


    cdef public bint gles
    cdef public bint angle

    cdef public bint did_init
    cdef public object window
    cdef public tuple virtual_size
    cdef public tuple physical_size
    cdef public tuple drawable_size
    cdef public tuple virtual_box
    cdef public tuple physical_box
    cdef public double last_redraw_time
    cdef public double redraw_period
    cdef public dict info
    cdef public object old_fullscreen
    cdef public object fullscreen_surface
    cdef public object display_info
    cdef public tuple clip_cache
    cdef public tuple default_clip
    cdef public double dpi_scale
    cdef public object shader_cache
    cdef public set gl_extensions
    cdef public bint ever_set_position

    # Tracks the window size and position, so they're saved only once stable.
    cdef public object window_geometry_debouncer

    cdef public tuple clip_rtt_box

    cdef public double draw_per_phys
    cdef public tuple drawable_viewport

    cdef public object draw_per_virt
    cdef public Matrix virt_to_draw
    cdef public Matrix draw_to_virt

    cdef public bint auto_mipmap

    # The matrix that goes from drawable space to the window. This isn't used
    # directly, it's used to determine if something is being drawn in a wa
    # that it should be lined up with pixels.
    cdef public Matrix draw_transform

    cdef public int fast_redraw_frames

    # The color texture object used for offscreen rendering.
    cdef public GLuint color_renderbuffer

    # The depth renderbuffer object used for offscreen rendering.
    cdef public GLuint depth_renderbuffer

    # The framebuffer object used for offscreen rendering.
    cdef public GLuint fbo

    # The framebuffer textures are attached to, so they can be drawn into directly
    # instead of copied from fbo. Zero when the driver requires the copy path.
    cdef GLuint texture_fbo

    # The depth renderbuffer currently attached to texture_fbo, or zero for none.
    cdef GLuint texture_fbo_depth

    # True if texture_fbo is complete with depth_renderbuffer attached beside a
    # smaller texture. False if there is no depth renderbuffer or texture_fbo,
    # and on GLES 2 and WebGL, which require attachments of the same size, so
    # render-to-texture of renders that enable the depth test uses the copy
    # path there.
    cdef bint texture_fbo_depth_ok

    # The color texture object used for pixel tests (1x1).
    cdef public GLuint color_renderbuffer_1px

    # The depth renderbuffer object used for pixel tests. (1x1)
    cdef public GLuint depth_renderbuffer_1px

    # The framebuffer object used for pixel tests (1x1)
    cdef public GLuint fbo_1px

    # True if the context supports glInvalidateFramebuffer, so invalidate_depth
    # tells the driver depth (and the window's stencil) needn't be kept.
    cdef public bint invalidate_depth_supported

    # The texture_loader singleton.
    cdef public TextureLoader texture_loader

    cdef public GLStateCache state_cache

    # The vertex array object bound for the lifetime of a core-profile
    # context, which has no default one.
    cdef GLuint default_vao

    # The default FBO.
    cdef public GLuint default_fbo

    # The current FBO.
    cdef public GLuint current_fbo

    # Was the window maximized?
    cdef public bint maximized

    cdef bint context_uses_core_profile(self, object version) except *

    cdef void create_default_vao(self) noexcept nogil

    cdef void change_fbo(self, GLuint fbo)

    cdef void invalidate_depth(self)


cdef class GL2DrawingContext:

    # The width and height of the drawable surface that will be affected
    # by the draw operations.
    cdef float width
    cdef float height

    # Is debugging enabled?
    cdef bint debug

    # Caches a second GL2DrawingContext returned when child_context() is called.
    cdef GL2DrawingContext _child_context

    # A matrix that maps camera-space coordinates to viewport coordinates.
    cdef Matrix projection_matrix

    # A matrix that maps world-space coordinates to camera-space coordinates.
    cdef Matrix view_matrix

    # The projection and view matrices, multiplied together.
    cdef Matrix projectionview_matrix

    # A matrix that maps model-space coordinates to
    cdef Matrix model_matrix

    # The clipping Polygon
    cdef Polygon clip_polygon

    # A tuple giving the names of shaders that will be applied to the model.
    cdef tuple shaders

    # A dictionary mapping uniforms names to values.
    cdef dict uniforms

    # A dictionary mapping property names to values.
    cdef dict properties

    # Is the pixel perfect transform eligible to be performed?
    cdef bint pixel_perfect

    # Has depth been enabled?
    cdef bint has_depth

    # How many pixels of the framebuffer being drawn into there are per unit of the render being drawn, horizontally.
    # This is the drawable pixels per virtual pixel for the screen, and texels per unit of the render for a texture.
    cdef float pixels_per_unit

    # Enables or disables face culling. None if disabled. If enabled, "cw" or "ccw", giving the
    # winding order in the Ren'Py virtual coordinate system.
    cdef object cull_face

    cdef GLStateCache state_cache

    cdef GL2DrawingContext child_context(self)

    cdef dict merge_properties(self, dict old, dict child)

    cpdef void merge_uniforms(self, dict uniforms)

    cdef void correct_pixel_perfect(self)

    cdef object draw_model(self, model)

    cdef void set_text_rect(self, Render r)

    cdef object draw_one(self, what)
