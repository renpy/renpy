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

init python:

    def directory_is_writable(path):
        test = os.path.join(path, "renpy test do not use")

        try:
            if os.path.isdir(test):
                os.rmdir(test)

            os.mkdir(test)
            os.rmdir(test)

            return True

        except Exception:
            return False

    def choose_directory(default_path):
        """
        Pops up a directory chooser.

        `default_path`
            The directory the chooser starts in, which is also returned if the user does not choose one. If None,
            the system decides where the chooser starts. If None and the chooser fails, the directory containing
            config.renpy_base is returned.

        If the chooser fails, this tells the user why before it returns.

        Returns a (path, is_default) tuple, where path is the chosen directory,
        and is_default is true if and only if it was chosen by default mechanism
        rather than user choice.
        """

        from renpy import pygame

        location = None

        if default_path is not None and os.path.isdir(default_path):
            location = default_path

            # The chooser may run in another process, so it needs an absolute path. The Windows shell only accepts its
            # own separators, which abspath provides. Elsewhere, abspath could change where a path with a link leads.
            if renpy.windows:
                location = os.path.abspath(location)
            elif not os.path.isabs(location):
                location = os.path.join(os.getcwd(), location)

            # The trailing separator makes the chooser start inside the directory, rather than in its parent.
            location = os.path.join(location, "")

        try:
            paths = pygame.dialogs.open_folder(title=__("Select Projects Directory"), location=location)
            path = paths[0] if paths else None

        except pygame.error as e:
            renpy.write_log("The directory chooser failed: %s", e)

            reason = "[exception!q]"

            if renpy.linux:
                reason += "\n\n" + __("On Linux, the directory chooser needs an XDG desktop portal that provides a file chooser, or the zenity program.")

            interface.info(_("The directory chooser failed."), reason, exception=str(e))

            path = None

            if default_path is None:
                try:
                    default_path = os.path.dirname(os.path.abspath(config.renpy_base))
                except Exception:
                    default_path = os.path.abspath(config.renpy_base)

        # Path being None means nothing was selected.
        if not path:

            if default_path is None or not os.path.isdir(default_path) or not directory_is_writable(default_path):
                interface.error(_("No directory was selected, but one is required."))

            return default_path, True

        if not os.path.isdir(path):
            interface.error(_("The selected directory does not exist."))
        elif not directory_is_writable(path):
            interface.error(_("The selected directory is not writable."))

        return path, False
