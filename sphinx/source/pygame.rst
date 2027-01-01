======
pygame
======

A lot of Ren'Py internals depend on a vendored reimplementation of the
pygame API, built on top of SDL. It is accessible as the ``renpy.pygame``
package::

    from renpy import pygame

When Ren'Py starts, this package is also registered under the ``pygame``
and ``pygame_sdl2`` names, so ``import pygame`` also works inside game
code.

Compatibility
-------------

Ren'Py's pygame tries to be compatible with the non-deprecated public API
of the `pygame-ce <https://github.com/pygame-community/pygame-ce>`_
project. If some things are missing, you can file a feature request to
have them added.

At the same time, Ren'Py's pygame adds extra things beyond the pygame
API, but those are considered an implementation detail. If you need some
non-standard API to be accessible, you can file a feature request to have
it exposed through the ``renpy`` namespace.

Submodules
----------

The following submodules are available. Note that the ``Surface`` and
``Rect`` classes are also available directly from the package root.

``color``
    The Color class and named colors.

``constants``
    Event types and other constants. The same constants are also available
    as ``locals``, and directly in the ``renpy.pygame`` namespace.

``controller``
    Game controller support.

``dialogs``
    Native file dialogs and message boxes. This is a Ren'Py addition that is
    not part of the pygame API. ``open_file``, ``save_file``, and
    ``open_folder`` show the operating system's file chooser, and
    ``message_box`` shows a message with a choice of buttons. The
    docstrings of these functions describe their arguments.

    File dialogs are available on Windows, macOS, and Linux. On Android,
    iOS, and the web, they report an error. On Linux, file dialogs need an
    XDG desktop portal that provides a file chooser, or the ``zenity``
    program if there is no portal.

    Message boxes are available on all platforms. On Linux, they use
    ``zenity`` if it is installed, and otherwise need an X11 display, which
    can be XWayland. If ``SDL_VIDEO_DRIVER`` limits SDL to Wayland, they
    need ``zenity``. They do not use the portal. On the web, a message box
    with more than one button needs a web runtime built with JSPI, which is
    the default.

``display``
    Display and window initialization and management.

``draw``
    Drawing shapes, such as rectangles, polygons, circles and lines, onto
    surfaces.

``event``
    Access to the event queue. The events and their attributes are listed
    in :doc:`pygame_events`.

``gfxdraw``
    Antialiased drawing primitives.

``image``
    Loading and saving images. For example, ``pygame.image.save`` can save
    a surface to a PNG file.

``joystick``
    Joystick support.

``key``
    Keyboard state.

``mouse``
    Mouse state.

``power``
    Power state information.

``rect``
    The Rect class.

``scrap``
    Clipboard access.

``surface``
    The Surface class.

``time``
    Time-related functions, including the ``Clock`` class.

``transform``
    Surface transformations, such as scaling, rotation and flipping.
