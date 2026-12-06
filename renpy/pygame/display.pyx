# Copyright 2014-2026 Tom Rothamel <pytom@bishoujo.us>
# Copyright 2014 Patrick Dawson <pat@dw.is>
#
# This software is provided 'as-is', without any express or implied
# warranty.  In no event will the authors be held liable for any damages
# arising from the use of this software.
#
# Permission is granted to anyone to use this software for any purpose,
# including commercial applications, and to alter it and redistribute it
# freely, subject to the following restrictions:
#
# 1. The origin of this software must not be misrepresented; you must not
#    claim that you wrote the original software. If you use this software
#    in a product, an acknowledgment in the product documentation would be
#    appreciated but is not required.
# 2. Altered source versions must be plainly marked as such, and must not be
#    misrepresented as being the original software.
# 3. This notice may not be removed or altered from any source distribution.

from .sdl cimport *
from .sdl3_gfx cimport *
from .surface cimport *
from .rect cimport to_sdl_rect

from libc.stdlib cimport calloc, free
from libc.stdint cimport uintptr_t
from .error import error

cdef extern from "SDL3/SDL_main.h":
    pass

import warnings
import os

# Pick a value for GL_SWAP_CONTROL that is unlikely to conflict with
# future SDL values.
GL_SWAP_CONTROL = -1

# True if we are on ios.
ios = ("PYGAME_IOS" in os.environ)

# This inits SDL proper, and should be called by the other init methods.

# A map from a renpy.pygame hint to what it was set to.
_pygame_hints = { }

def hint(hint, value, priority=1):

    if str(hint).startswith("renpy.pygame"):
        _pygame_hints[str(hint)] = str(value)
        return

    if not isinstance(hint, bytes):
        hint = hint.encode("utf-8")

    if not isinstance(value, bytes):
        value = value.encode("utf-8")

    SDL_SetHintWithPriority(hint, value, priority)


def set_windows_dpi_awareness(high_pixel_density):
    if "SDL_WINDOWS_DPI_AWARENESS" in os.environ:
        return

    value = "permonitorv2" if high_pixel_density else "unaware"
    hint("SDL_WINDOWS_DPI_AWARENESS", value, SDL_HINT_NORMAL)


def _get_hint(hint, default):
    hint = str(hint)

    if hint in _pygame_hints:
        return _pygame_hints[hint]

    if hint in os.environ:
        return os.environ[hint]

    return default


main_done = False

def sdl_main_init():
    global main_done

    if main_done:
        return

    SDL_SetMainReady()

    if not SDL_Init(0):
        raise error()

    main_done = True

# True if init has been called without quit being called.
init_done = False

def init():

    if init_done:
        return

    sdl_main_init()

    if not SDL_InitSubSystem(SDL_INIT_VIDEO):
        raise error()

    from . import event
    event.init()

    global init_done
    init_done = True



def quit(): # @ReservedAssignment

    global init_done
    global main_window

    if main_window:
        main_window.destroy()
        main_window = None


    SDL_QuitSubSystem(SDL_INIT_VIDEO)

    init_done = False

def get_init():
    return init_done


# The window that is used by the various module globals.
main_window = None

try:
    import androidembed
except ImportError:
    androidembed = None


cdef class Window:
    def __init__(self, title, resolution=(0, 0), flags=0, depth=0, pos=(SDL_WINDOWPOS_UNDEFINED, SDL_WINDOWPOS_UNDEFINED), Surface shape=None):

        if not isinstance(title, bytes):
            title = title.encode("utf-8")

        self.create_flags = flags

        # If we do not get the AVOID_GL hint, we always create a GL-compatible
        # window. This lets us change the OPENGL flag later on.
        if int(_get_hint("renpy.pygame_AVOID_GL", "0")) or os.environ.get("SDL_VIDEODRIVER") == "dummy":
            gl_flag = 0
        else:
            gl_flag = SDL_WINDOW_OPENGL

        self.window = NULL

        if androidembed is not None:
            self.window = SDL_GL_GetCurrentWindow()

            if self.window:

                # Android bug - a RGB_565 format is likely to mean the window
                # wasn't created properly, so re-make it.
                if SDL_GetWindowPixelFormat(self.window) == SDL_PIXELFORMAT_RGB565:
                    SDL_DestroyWindow(self.window)
                    self.window = NULL
                else:
                    SDL_SetWindowTitle(self.window, title)

        if not self.window:

            flags |= SDL_WINDOW_HIDDEN

            if shape is not None:
                flags |= SDL_WINDOW_TRANSPARENT

            self.window = SDL_CreateWindow(
                title,
                resolution[0], resolution[1], flags | gl_flag)

            if not self.window:
                raise error()

            if shape is not None:
                SDL_SetWindowShape(self.window, shape.sdl_surface)


            if pos != (SDL_WINDOWPOS_UNDEFINED, SDL_WINDOWPOS_UNDEFINED):
                SDL_SetWindowPosition(self.window, pos[0], pos[1])

        if not self.window:
            raise error()

        # From here on, the window exists. So we have to call self.destroy if
        # an exception occurs.

        try:

            if flags & SDL_WINDOW_OPENGL:

                self.gl_context = SDL_GL_CreateContext(self.window)

                if self.gl_context == NULL:
                    raise error()

                SDL_GL_MakeCurrent(self.window, self.gl_context)

                if not ios:
                    # Try setting the swap interval - first positive, then negated
                    # to deal with the case where the negative interval isn't
                    # supported. Then give up and carry on.
                    if not SDL_GL_SetSwapInterval(default_swap_control):
                        if default_swap_control < 0:
                            SDL_GL_SetSwapInterval(-default_swap_control)

            self.create_surface()

        except:
            self.destroy()
            raise

        SDL_ShowWindow(self.window)

    def create_surface(self):
        """
        Creates the surface associated with this window.
        """

        cdef int w, h
        SDL_GetWindowSize(self.window, &w, &h)

        if self.gl_context:

            # For now, make this the size of the window so get_size() works.
            # TODO: Make this a bit less wasteful of memory, even if it means
            # we lie about the actual size of the pixel array.
            self.surface = Surface((w, h), 0, 32)

        else:

            self.window_surface = SDL_GetWindowSurface(self.window)

            # If the surface is 32-bit, we can use it directly. Otherwise,
            # we need to create a 32-bit proxy surface.
            if self.window_surface.format == SDL_PIXELFORMAT_RGBA32:

                self.surface = Surface(())
                self.surface.sdl_surface = self.window_surface
                self.surface.owns_surface = False
                self.surface.window_surface = True

            else:
                self.surface = Surface((w, h), 0, 32)

        self.surface.get_window_flags = self.get_window_flags


    def __reduce__(self):
        """
        Pickles a window as a reference to the main window, so that an event
        whose `window` attribute is a window can be saved. Unpickling gives the
        main window that exists at that time, or None if there is none.
        """

        return (get_window, ())


    def destroy(self):
        """
        This should be called before the window is deleted.
        """

        if self.gl_context != NULL:
            SDL_GL_DestroyContext(self.gl_context)

            self.gl_context = NULL

        if self.surface:

            # Break the cycle that prevents refcounting from collecting this
            # object.
            self.surface.get_window_flags = None

            # Necessary to collect the GL surface, doesn't hurt the window surface.
            self.surface = None

        # Cleared so that SDL never ends up with a dangling pointer.
        if self.window != NULL:
            SDL_DestroyWindow(self.window)

            self.window = NULL

    def resize(self, size, opengl=False, fullscreen=None, maximized=None):
        """
        Resizes the window to `size`, which must be a width, height tuple. If opengl
        is true, adds an OpenGL context, if it's missing. Otherwise, removes the
        opengl context if present.
        """

        flags = SDL_GetWindowFlags(self.window)

        if fullscreen is None:
            fullscreen = flags & SDL_WINDOW_FULLSCREEN

        if maximized is None:
            maximized = flags & SDL_WINDOW_MAXIMIZED

        if fullscreen:
            maximized = False

        # Prevents a loop between the surface and this object.
        self.surface.get_window_flags = None

        if self.gl_context and not opengl:
            SDL_GL_DestroyContext(self.gl_context)
            self.gl_context = NULL

        cdef int cur_width = 0
        cdef int cur_height = 0

        if (not fullscreen) and (not maximized) and (flags & SDL_WINDOW_MAXIMIZED):
            SDL_RestoreWindow(self.window)

        if fullscreen:

            if not SDL_SetWindowFullscreen(self.window, 1):
                fullscreen = False

        if not fullscreen:
            SDL_SetWindowFullscreen(self.window, 0)

        if (not fullscreen) and (not maximized):

            width, height = size

            SDL_GetWindowSize(self.window, &cur_width, &cur_height)

            if (cur_width != width) or (cur_height != height):
                SDL_SetWindowSize(self.window, width, height)

        if maximized:
            SDL_MaximizeWindow(self.window)

        # Create a missing GL context.
        if opengl and not self.gl_context:
            self.gl_context = SDL_GL_CreateContext(self.window)

            if self.gl_context == NULL:
                raise error()

        self.create_surface()

    def recreate_gl_context(self, always=False):
        """
        Makes a GL context current on this window. Callers must treat all GL state as unknown
        afterwards. Returns True if the context is a different one from before, so GL objects
        created in the old context are gone and their names may be reused, or False if this
        window's existing context was made current again, keeping its objects.

        Uses the context already current on this window if there is one (on Android, SDL replaces
        a context it couldn't restore on resume with a new current one), then this window's own
        context, and otherwise creates a new one. A context current on another window is never
        adopted.

        If `always` is true, this window's context is destroyed and a new one created, for when
        the context may be broken without SDL reporting it (on Windows, after the window is
        restored from being minimized).
        """

        cdef SDL_GLContext current = SDL_GL_GetCurrentContext()

        if always:

            if self.gl_context != NULL:
                SDL_GL_DestroyContext(self.gl_context)
                self.gl_context = NULL

        elif current != NULL and SDL_GL_GetCurrentWindow() == self.window:

            # Use the context current on this window: ours, or one SDL created.
            if SDL_GL_MakeCurrent(self.window, current):
                replaced = current != self.gl_context
                self.gl_context = current
                return replaced

        elif self.gl_context != NULL and SDL_GL_MakeCurrent(self.window, self.gl_context):

            # No context was current on this window, but ours could be made current.
            return False

        self.gl_context = SDL_GL_CreateContext(self.window)

        if self.gl_context == NULL:
            raise error()

        SDL_GL_MakeCurrent(self.window, self.gl_context)

        return True

    def get_window_flags(self):
        rv = SDL_GetWindowFlags(self.window)

        if self.gl_context:
            rv = rv | SDL_WINDOW_OPENGL
        else:
            rv = rv & ~SDL_WINDOW_OPENGL

        return rv

    def proxy_window_surface(self):
        SDL_BlitSurface(self.surface.sdl_surface, NULL, self.window_surface, NULL)

    def flip(self):
        cdef const char *err

        if self.gl_context != NULL:
            with nogil:
                SDL_ClearError()

                SDL_GL_SwapWindow(self.window)

                err = SDL_GetError()

            if err[0]:
                raise error(err)

        else:

            if self.surface.sdl_surface != self.window_surface:
                self.proxy_window_surface()

            with nogil:
                SDL_UpdateWindowSurface(self.window)

    def get_surface(self):
        return self.surface

    def update(self, rectangles=None):

        cdef SDL_Rect *rects
        cdef int count = 0

        if rectangles is None:
            self.flip()
            return

        if self.surface.sdl_surface != self.window_surface:
            self.proxy_window_surface()

        if not isinstance(rectangles, list):
            rectangles = [ rectangles ]

        rects = <SDL_Rect *> calloc(len(rectangles), sizeof(SDL_Rect))
        if rects == NULL:
            raise MemoryError("Couldn't allocate rectangles.")

        try:

            for i in rectangles:
                if i is None:
                    continue

                to_sdl_rect(i, &rects[count])
                count += 1

            SDL_UpdateWindowSurfaceRects(self.window, rects, count)

        finally:
            free(rects)

    def get_wm_info(self):
        return { }

    def get_active(self):
        if SDL_GetWindowFlags(self.window) & (SDL_WINDOW_HIDDEN | SDL_WINDOW_MINIMIZED):
            return False
        else:
            return True

    def get_refresh_rate(self):
        """
        Returns the refresh rate of the display the window is on, or 0.0 if
        it is unknown.
        """

        cdef SDL_DisplayID display_id
        cdef const SDL_DisplayMode *dm

        display_id = SDL_GetDisplayForWindow(self.window)
        if not display_id:
            return 0.0

        dm = SDL_GetCurrentDisplayMode(display_id)
        if dm == NULL:
            return 0.0

        return dm.refresh_rate

    def iconify(self):
        SDL_MinimizeWindow(self.window)
        return True

    def toggle_fullscreen(self):
        if SDL_GetWindowFlags(self.window) & (SDL_WINDOW_FULLSCREEN):
            if not SDL_SetWindowFullscreen(self.window, 0):
                raise error()
        else:
            if not SDL_SetWindowFullscreen(self.window, SDL_WINDOW_FULLSCREEN):
                raise error()

        return True

    def set_icon(self, Surface surface):
        SDL_SetWindowIcon(self.window, surface.sdl_surface)

    def set_caption(self, title):

        if not isinstance(title, bytes):
            title = title.encode("utf-8")

        SDL_SetWindowTitle(self.window, title)

    def get_drawable_size(self):
        cdef int w, h

        SDL_GetWindowSizeInPixels(self.window, &w, &h)
        return w, h

    def get_window_display_scale(self):
        return SDL_GetWindowDisplayScale(self.window)

    def get_window_pixel_density(self):
        return SDL_GetWindowPixelDensity(self.window)

    def get_size(self):
        cdef int w, h

        SDL_GetWindowSize(self.window, &w, &h)
        return w, h

    def restore(self):
        SDL_RestoreWindow(self.window)

    def maximize(self):
        SDL_MaximizeWindow(self.window)

    def minimize(self):
        SDL_MinimizeWindow(self.window)

    def get_sdl_window_pointer(self):
        """
        Returns the pointer to the SDL_Window corresponding to this window.
        """

        import ctypes
        return ctypes.c_void_p(<uintptr_t> self.window)

    def get_position(self):
        cdef int x, y

        SDL_GetWindowPosition(self.window, &x, &y)
        return x, y

    def set_position(self, pos):
        SDL_SetWindowPosition(self.window, pos[0], pos[1])



# The icon that's used for new windows.
default_icon = None

# The title that's used for new windows.
default_title = "renpy.pygame window"

# The default gl_swap_control
default_swap_control = 1

def set_mode(resolution=(0, 0), flags=0, depth=0, pos=(SDL_WINDOWPOS_UNDEFINED, SDL_WINDOWPOS_UNDEFINED)):
    global main_window

    RESIZE_FLAGS = SDL_WINDOW_OPENGL | SDL_WINDOW_FULLSCREEN

    if main_window:

        if (flags & ~RESIZE_FLAGS) == (main_window.create_flags & ~RESIZE_FLAGS):
            main_window.resize(resolution, flags & SDL_WINDOW_OPENGL, flags & SDL_WINDOW_FULLSCREEN)
            return main_window.surface

        else:
            main_window.destroy()

            # Don't leave a destroyed window behind.
            main_window = None

    main_window = Window(default_title, resolution, flags, depth, pos=pos)

    if default_icon is not None:
        main_window.set_icon(default_icon)

    return main_window.surface

def destroy():
    global main_window

    if main_window is not None:
        main_window.destroy()
        main_window = None

def get_surface():
    if main_window is None:
        return None

    return main_window.get_surface()

def get_window():
    """
    Returns the Window created by set_mode, or None if no such window
    exists.
    """

    return main_window

def flip():
    if main_window:
        main_window.flip()

def update(rectangles=None):
    if main_window:
        main_window.update(rectangles)

def get_driver():
    cdef const char *driver = SDL_GetCurrentVideoDriver()

    if driver == NULL:
        raise error()

    return driver

class Info(object):

    def __init__(self):
        cdef const SDL_DisplayMode *dm
        cdef const SDL_PixelFormatDetails *format
        cdef SDL_DisplayID *display_ids
        cdef int num_displays = 0
        cdef SDL_DisplayID display_id = 0

        display_ids = SDL_GetDisplays(&num_displays)

        if display_ids == NULL:
            raise error()

        if num_displays > 0:
            display_id = display_ids[0]

        SDL_free(display_ids)

        if display_id == 0:
            raise error("No displays are available.")

        dm = SDL_GetCurrentDisplayMode(display_id)
        if dm == NULL:
            raise error()

        format = SDL_GetPixelFormatDetails(dm.format)
        if format == NULL:
            raise error()

        self.bitsize = format.bits_per_pixel
        self.bytesize = format.bytes_per_pixel

        self.masks = (
            format.Rmask,
            format.Gmask,
            format.Bmask,
            format.Amask,
            )

        self.shifts = (
            format.Rshift,
            format.Gshift,
            format.Bshift,
            format.Ashift,
            )

        self.losses = (
            8 - format.Rbits,
            8 - format.Gbits,
            8 - format.Bbits,
            8 - format.Abits,
            )

        if main_window:
            self.current_w, self.current_h = main_window.surface.get_size()
        else:

            self.current_w = dm.w
            self.current_h = dm.h

        self.refresh_rate = dm.refresh_rate

        # The rest of these are just guesses.
        self.hw = False
        self.wm = True
        self.video_mem = 256 * 1024 * 1024

        self.blit_hw = False
        self.blit_hw_CC = False
        self.blit_hw_A = False

        self.blit_sw = False
        self.blit_sw_CC = False
        self.blit_sw_A = False

    def __repr__(self):
        return "<Info({!r})>".format(self.__dict__)


def get_wm_info():
    if main_window:
        return main_window.get_wm_info()

    return {}

def get_display_bounds():
    """
    For each active display, returns a tuple (x, y, w, h) the position and size
    of the display.
    """

    cdef int num_displays, i
    cdef SDL_Rect rect
    cdef SDL_DisplayID *display_ids = SDL_GetDisplays(&num_displays)

    if display_ids == NULL:
        raise error()

    rv = [ ]

    try:
        for i in range(num_displays):
            if SDL_GetDisplayBounds(display_ids[i], &rect):
                rv.append( (rect.x, rect.y, rect.w, rect.h) )
            else:
                raise error()
    finally:
        SDL_free(display_ids)

    return tuple(rv)

def get_usable_display_bounds():
    """
    For each active display, returns a tuple (x, y, w, h) the position and size
    of the usable display area (i.e., minus task bars, etc).
    """

    cdef int num_displays, i
    cdef SDL_Rect rect
    cdef SDL_DisplayID *display_ids = SDL_GetDisplays(&num_displays)

    if display_ids == NULL:
        raise error()

    rv = [ ]

    try:
        for i in range(num_displays):
            if SDL_GetDisplayUsableBounds(display_ids[i], &rect):
                rv.append( (rect.x, rect.y, rect.w, rect.h) )
            else:
                raise error()
    finally:
        SDL_free(display_ids)

    return tuple(rv)


def get_num_video_displays():
    """
    Returns the number of video displays connected to the system.
    """

    cdef int num_displays = 1
    cdef SDL_DisplayID *display_ids = SDL_GetDisplays(&num_displays)

    SDL_free(display_ids)

    return num_displays


def gl_has_current_context():
    """
    Returns True if an OpenGL context is current on the calling thread. On Android, SDL releases the
    context while the app is paused, and creating one then blocks until the app resumes.
    """

    return SDL_GL_GetCurrentContext() != NULL

def gl_reset_attributes():
    SDL_GL_ResetAttributes()

def gl_set_attribute(flag, value):

    if flag == GL_SWAP_CONTROL:
        if ios:
            return

        global default_swap_control

        # Try setting the swap interval - first positive, then negated
        # to deal with the case where the negative interval isn't
        # supported. Then give up and carry on.
        if not SDL_GL_SetSwapInterval(value):
            SDL_GL_SetSwapInterval(-value)

        default_swap_control = value
        return

    if not SDL_GL_SetAttribute(flag, value):
        raise error()

def gl_get_attribute(flag):
    cdef int rv

    if flag == GL_SWAP_CONTROL:
        if not SDL_GL_GetSwapInterval(&rv):
            raise error()

        return rv

    if not SDL_GL_GetAttribute(flag, &rv):
        raise error()

    return rv

def gl_load_library(path):
    if path is None:
        if not SDL_GL_LoadLibrary(NULL):
            raise error()
    else:
        if not SDL_GL_LoadLibrary(path):
            raise error()

def gl_unload_library():
    SDL_GL_UnloadLibrary()

def get_active():
    if main_window:
        return main_window.get_active()
    return False

def get_refresh_rate():
    if main_window:
        return main_window.get_refresh_rate()
    return 0.0

def iconify():
    if main_window:
        return main_window.iconify()

    return False

def toggle_fullscreen():
    if main_window:
        return main_window.toggle_fullscreen()

    return True

def set_gamma(red, green=None, blue=None):
    if main_window:
        return main_window.set_gamma(red, green, blue)
    return False

def set_gamma_ramp(red, green, blue):
    if main_window:
        return main_window.set_gamma_ramp(red, green, blue)
    return False

def set_icon(surface):
    global default_icon

    default_icon = surface.copy()

    if main_window is not None:
        main_window.set_icon(default_icon)

def set_caption(title, icontitle = None):
    global default_title

    default_title = title

    if main_window:
        main_window.set_caption(default_title)

def get_caption():
    return default_title

def get_drawable_size():
    if main_window:
        return main_window.get_drawable_size()
    return None

def get_display_content_scale():
    scale = SDL_GetDisplayContentScale(SDL_GetPrimaryDisplay())
    return scale if scale > 0.0 else 1.0

def get_window_display_scale():
    if main_window:
        return main_window.get_window_display_scale()
    return None

def get_window_pixel_density():
    if main_window:
        return main_window.get_window_pixel_density()
    return None

def get_size():
    if main_window:
        return main_window.get_size()
    return None

def get_position():
    if main_window:
        return main_window.get_position()
    return None

def set_position(pos):
    if main_window:
        return main_window.set_position(pos)
    return False


def set_screensaver(state):
    """
    Sets the screenslaver to `state`.
    """

    if state:
        SDL_EnableScreenSaver()
    else:
        SDL_DisableScreenSaver()


def get_platform():
    return SDL_GetPlatform().decode("utf-8")


cdef api SDL_Window *PyWindow_AsWindow(window):
    """
    Returns a pointer to the SDL_Window corresponding to `window`. If `window`
    is None, a pointer to the main window is returned. NULL is returned if
    there is no main window.
    """

    if window is None:
        window = main_window

    if window is None:
        return NULL

    return (<Window> window).window
