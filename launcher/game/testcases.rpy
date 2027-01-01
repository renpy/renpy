init python:

    def check_dists_license():
        """
        Checks that every archive built for the current project contains
        renpy/LICENSE.txt, and that it matches sphinx/source/license.rst.
        Returns True if so, and raises an exception otherwise.
        """

        import tarfile
        import zipfile

        with open(os.path.join(config.renpy_base, "sphinx", "source", "license.rst"), "rb") as f:
            license = f.read()

        p = project.current
        destination = os.path.join(p.parent_path, p.dump["build"]["destination"])

        archives = [ i for i in os.listdir(destination) if i.endswith((".zip", ".tar.bz2")) ]

        if not archives:
            raise Exception("No archives were built in {}.".format(destination))

        for fn in archives:
            path = os.path.join(destination, fn)

            if fn.endswith(".zip"):
                with zipfile.ZipFile(path) as zf:
                    names = [ i for i in zf.namelist() if i.endswith("/renpy/LICENSE.txt") ]
                    contents = [ zf.read(i) for i in names ]
            else:
                with tarfile.open(path) as tf:
                    names = [ i for i in tf.getnames() if i.endswith("/renpy/LICENSE.txt") ]
                    contents = [ tf.extractfile(i).read() for i in names ]

            if not contents:
                raise Exception("{} does not contain renpy/LICENSE.txt.".format(fn))

            for name, data in zip(names, contents):
                if data != license:
                    raise Exception("{} in {} does not match license.rst.".format(name, fn))

        return True

    def check_updates():
        """Install the signed PC and Mac updates from their local blocks and compare them with the desktop builds."""
        import hashlib
        import json
        from pathlib import Path
        import shutil
        import sys
        import tempfile
        import zipfile

        from renpy.ecsign import VerifyingKey
        import renpy.mldsakey as mldsakey
        from renpy.update.common import FileList
        from renpy.update.update import Update

        dest = Path(project.current.parent_path) / project.current.dump["build"]["destination"]
        index = (dest / "updates.json").read_bytes()
        key = VerifyingKey.from_pem((dest / "public_key.pem").read_bytes())
        key.verify((dest / "updates.ecdsa").read_bytes(), index)
        mldsa_key = mldsakey.VerifyingKey.from_pem((dest / "public_key_mldsa.pem").read_bytes())

        if not mldsa_key.verify((dest / "updates.mldsa").read_bytes(), index):
            raise Exception("updates.mldsa does not verify with public_key_mldsa.pem.")

        packages = json.loads(index)

        class LocalUpdate(Update):
            def download_block_file(self, filename, plan):
                # The updater deletes its downloaded copy after applying it.
                return shutil.copyfile(dest / "rpu" / filename, Path(self.updatedir) / filename)

        for variant in ("pc", "mac"):
            info = packages[variant]
            data = (dest / info["rpu_url"]).read_bytes()
            if hashlib.sha256(data).hexdigest() != info["rpu_digest"]:
                raise Exception("Incorrect file list digest for the {} update.".format(variant))

            files = FileList.decode(data)
            with tempfile.TemporaryDirectory(prefix="renpy-update-test-") as root:
                update = LocalUpdate(None, [files], root, [], progress_callback=lambda message, done: None)
                update.init()
                update.update()

                base = project.current.dump["build"]["directory_name"]
                with zipfile.ZipFile(dest / (base + "-" + variant + ".zip")) as archive:
                    runtime = "lib/python{}.{}/encodings/__init__.pyc".format(*sys.version_info[:2])
                    executable = project.current.dump["build"]["executable_name"]
                    launcher = executable + ".exe" if variant == "pc" else executable + ".app/Contents/MacOS/" + executable
                    for name in ("renpy/LICENSE.txt", "game/script.rpyc", runtime, launcher):
                        member, = [i for i in archive.namelist() if ("/" + i).endswith("/" + name)]
                        installed, = [i.name for i in files.files if ("/" + i.name).endswith("/" + name)]
                        if (Path(root) / installed).read_bytes() != archive.read(member):
                            raise Exception("{} differs between the {} archive and update.".format(name, variant))

                    paths = archive.namelist() + [i.name for i in files.files]
                    for path in paths:
                        if any(part in ("python3.9", "python3.11", "python3.12",
                                        "libpython3.9.dll", "libpython3.11.dll", "libpython3.12.dll")
                               for part in path.split("/")):
                            raise Exception("Old Python runtime in {}: {}".format(variant, path))

        return True

    def check_mobile_license():
        """
        Checks that the android and ios packages for the current project contain
        renpy/LICENSE.txt, and that it matches sphinx/source/license.rst. These packages
        are directories that aren't part of a normal build, so they're built to a temporary
        directory. Only the license is copied, as this blocks the event loop while it runs.
        Returns True if so, and raises an exception otherwise.
        """

        import shutil
        import tempfile

        class LicenseFilter(object):
            def filter(self, file, variant, format):
                return file.name == "renpy/LICENSE.txt"

        with open(os.path.join(config.renpy_base, "sphinx", "source", "license.rst"), "rb") as f:
            license = f.read()

        tempdir = tempfile.mkdtemp(prefix="renpy-test-")

        try:
            for package in [ "android", "ios" ]:
                dest = os.path.join(tempdir, package)

                distribute.Distributor(project.current,
                    reporter=distribute.TextReporter(),
                    packages=[ package ],
                    build_update=False,
                    noarchive=True,
                    packagedest=dest,
                    report_success=False,
                    scan=False,
                    files_filter=LicenseFilter(),
                    )

                with open(os.path.join(dest, "renpy", "LICENSE.txt"), "rb") as f:
                    if f.read() != license:
                        raise Exception("renpy/LICENSE.txt in {} does not match license.rst.".format(package))
        finally:
            shutil.rmtree(tempdir)

        return True

    def check_web_keeps_updates():
        """
        Checks that building the web package, which has no updates, leaves the update index and signatures that an
        earlier build placed in the build destination alone. Like a web build started from the launcher, this gives
        packagedest and leaves build_update at its default. No files are packaged, as this blocks the event loop
        while it runs. Returns True if so, and raises an exception otherwise.
        """

        from pathlib import Path
        import tempfile

        class EmptyFilter(object):
            def filter(self, file, variant, format):
                return False

        dest = Path(project.current.parent_path) / project.current.dump["build"]["destination"]
        before = { fn : (dest / fn).read_bytes() for fn in ("updates.json", "updates.ecdsa", "updates.mldsa") }

        with tempfile.TemporaryDirectory(prefix="renpy-test-") as tempdir:
            distribute.Distributor(project.current,
                reporter=distribute.TextReporter(),
                packages=[ "web" ],
                noarchive=True,
                packagedest=os.path.join(tempdir, "game"),
                report_success=False,
                scan=False,
                files_filter=EmptyFilter(),
                web_transform_renpy=True,
                )

            if not os.path.exists(os.path.join(tempdir, "game.zip")):
                raise Exception("The web package was not built.")

        for fn, data in before.items():
            if not (dest / fn).exists():
                raise Exception("The web build deleted {}.".format(fn))

            if (dest / fn).read_bytes() != data:
                raise Exception("The web build changed {}.".format(fn))

        return True

    def check_package_failures():
        """
        Checks that failures while packaging reach the code that started the build.
        Returns True if so, and raises an exception otherwise.
        """

        import shutil
        import tempfile

        class FailingPackage(object):
            def close(self, progress=None):
                raise Exception("This failure is expected by the test.")

        distribute.ParallelPackage(FailingPackage(), None, "failing").close()

        try:
            distribute.wait_parallel_threads()
        except Exception as e:
            if "failing" not in str(e):
                raise
        else:
            raise Exception("A failure in a package thread was ignored.")

        tempdir = tempfile.mkdtemp(prefix="renpy-test-")

        try:
            # Zip has nothing to do, so it fails.
            package = distribute.ExternalZipPackage(os.path.join(tempdir, "empty.zip"))

            try:
                package.close()
            except Exception:
                pass
            else:
                raise Exception("A failure of zip was ignored.")

        finally:
            shutil.rmtree(tempdir)

        return True

    def theme_logical_lines(text):
        """
        Returns the logical lines the theme chooser finds in a file containing `text`.
        """

        import shutil
        import tempfile

        tempdir = tempfile.mkdtemp(prefix="renpy-test-")

        try:
            filename = os.path.join(tempdir, "options.rpy")

            with open(filename, "w", encoding="utf-8", newline="") as f:
                f.write(text)

            return list_logical_lines(filename)

        finally:
            shutil.rmtree(tempdir)

    def switch_theme_of_options(options):
        """
        Switches the theme of a temporary project whose options.rpy contains `options`, or that has no
        options.rpy if it is None. Returns a tuple of the text of options.rpy afterwards (None if there is none),
        the sorted names of the files in the project's game directory, and the name of the class of the
        exception that switch_theme raised (None if it returned).
        """

        import shutil
        import tempfile
        import types

        tempdir = tempfile.mkdtemp(prefix="renpy-test-")
        gamedir = os.path.join(tempdir, "game")
        filename = os.path.join(gamedir, "options.rpy")

        old_project = project.current
        old_theme = { k : getattr(store, k) for k in ("current_theme", "current_scheme") if hasattr(store, k) }

        try:
            os.mkdir(gamedir)

            if options is not None:
                with open(filename, "w", encoding="utf-8", newline="") as f:
                    f.write(options)

            project.current = types.SimpleNamespace(path=tempdir)
            store.current_theme, store.current_scheme = pick_theme("A White Tulip", "A White Tulip")

            error = None

            try:
                switch_theme()
            except renpy.game.CONTROL_EXCEPTIONS:
                raise
            except Exception as e:
                error = type(e).__name__

            text = None

            if os.path.exists(filename):
                with open(filename, "r", encoding="utf-8", newline="") as f:
                    text = f.read()

            return text, sorted(os.listdir(gamedir)), error

        finally:
            project.current = old_project

            for k in ("current_theme", "current_scheme"):
                if k in old_theme:
                    setattr(store, k, old_theme[k])
                elif hasattr(store, k):
                    delattr(store, k)

            shutil.rmtree(tempdir)


    def choose_directory_with(chosen, default_path):
        """
        Calls choose_directory with a directory chooser that gives `chosen`, a list of paths or an exception to
        raise. Returns what choose_directory returns, the location the chooser was asked to start in, and the messages
        shown to the user. All directories appear to be writable, as the one Ren'Py is in may not be.
        """

        from renpy.pygame import dialogs

        locations = [ ]
        messages = [ ]

        def open_folder(*, title, location):
            locations.append(location)

            if isinstance(chosen, Exception):
                raise chosen

            return chosen

        old_open_folder = dialogs.open_folder
        old_info = interface.info
        old_directory_is_writable = store.directory_is_writable

        dialogs.open_folder = open_folder
        interface.info = lambda message, *args, **kwargs: messages.append(message)
        store.directory_is_writable = lambda path: True

        try:
            return choose_directory(default_path), locations[0], messages
        finally:
            dialogs.open_folder = old_open_folder
            interface.info = old_info
            store.directory_is_writable = old_directory_is_writable


testsuite global:
    setup:
        # On a tree that has never run the launcher, it starts by asking for a language.
        pause until (screen "choose_language" or id "pref_btn")

        if screen "choose_language":
            click "Start using Ren'Py"

testcase change_language:
    parameter lang = [
        "arabic", "danish", "finnish", "french", "german",
        "greek", "indonesian", "italian", "japanese", "korean",
        "malay", "persian", "piglatin", "polish", "portuguese",
        "russian", "schinese", "spanish", "tchinese", "turkish",
        "ukrainian", "vietnamese", "None"]

    click id "pref_btn"
    click id "pref_general_btn"
    click id f"pref_change_language_btn_{lang}"

    click "Options" raw
    click "Theme" raw
    click "Install Libraries" raw
    click "Actions" raw
    click "Lint" raw
    click "Return" raw

    # click id "pref_options_btn"
    # click id "pref_theme_btn"
    # click id "pref_install_btn"
    # click id "pref_actions_btn"
    # click id "pref_lint_btn"
    # click id "return_btn"

testcase themes:
    click id "pref_btn"

    click id "pref_theme_btn"
    click id "pref_theme_dark_btn"
    click id "pref_theme_btn"
    click id "pref_theme_default_btn"
    # click id "pref_theme_btn"
    # click id "pref_theme_dark_btn"

    click id "return_btn"


testcase legacy_theme_options:
    description "The legacy theme chooser reads and rewrites an options.rpy whatever its last line ends with."

    # A file can end in a backslash, or in a comment that has no newline after it.
    assert eval theme_logical_lines("a = 1\nb = 2 \\") == [ "a = 1", "b = 2 \\" ]
    assert eval theme_logical_lines("a = 1\n# The end.") == [ "a = 1", "# The end." ]
    assert eval theme_logical_lines("") == [ ]

    # Parentheses, strings, comments, and a backslash before a newline keep a logical line going.
    assert eval theme_logical_lines("a = (1,\n    2) # (\nb = '#\n' \\\n    + ''\n") == [ "a = (1,\n    2) # (", "b = '#\n' \\\n    + ''" ]

    # With Windows line endings, each line keeps its carriage return, and a backslash still continues the line.
    assert eval theme_logical_lines("a = 1 \\\r\n    + 2\r\nb = 3\r\n") == [ "a = 1 \\\r\n    + 2\r", "b = 3\r" ]

    # The theme is switched in a file that ends in a comment, leaving a backup and nothing else.
    $ switched = switch_theme_of_options("init -1 python hide:\n    theme.a_white_tulip(\n        widget='#fff')\n# The end.")
    assert eval switched[1:] == ([ "options.rpy", "options.rpy.bak" ], None)
    assert eval switched[0].startswith("init -1 python hide:\n    theme.") and switched[0].endswith("\n# The end.\n")
    assert eval "widget='#fff'" not in switched[0]

    # A project without options.rpy is left as it was, without the file the new options are written to.
    assert eval switch_theme_of_options(None) == (None, [ ], "FileNotFoundError")


testsuite default:
    setup:
        python:
            import shutil
            import tempfile

            persistent.old_projects_directory = persistent.projects_directory

            if persistent.temp_projects_directory:
                if os.path.exists(persistent.temp_projects_directory):
                    shutil.rmtree(persistent.temp_projects_directory)

                os.mkdir(persistent.temp_projects_directory, 0o777)
            else:
                persistent.temp_projects_directory = tempfile.mkdtemp(prefix="renpy-test-")

            persistent.projects_directory = persistent.temp_projects_directory

    before testcase:
        $ _test.timeout = 5.0

    teardown:
        python:
            persistent.projects_directory = persistent.old_projects_directory
            if os.path.exists(persistent.temp_projects_directory):
                shutil.rmtree(persistent.temp_projects_directory)

            persistent.temp_projects_directory = None


    testcase new_project:
        click "refresh"
        click "Create New Project"

        click "Continue"

        # Name
        type "Test Project"
        click "Continue"

        # Size
        click "1280x720"
        click "Continue"

        # Color Selection
        click "Continue"


    testcase translate_project:
        click "Generate Translations"

        keysym "K_BACKSPACE" repeat 30

        type "piglatin"

        click "Generate Translations"
        click "Continue"

        click "Generate Translations"
        click "Extract String Translations"
        click "Continue"

        click "Generate Translations"
        click "Merge String Translations"
        click "Continue"

        click "Generate Translations"
        click "Update Default"


    testsuite extract_dialogue:
        before testcase:
            click "Extract Dialogue"
            click "Strip text tags"
            click "Escape quotes"
            click "Extract all"

        testcase tab_delimited:
            click "Tab-delimited"
            click "Continue"
            click "Continue"

        testcase text_only:
            click "Text Only"
            click "Continue"
            click "Continue"


    testcase recompile:
        click "Delete Persistent"
        click "Force Recompile"


    testcase build_project:
        $ _test.timeout = 60.0
        python:
            from pathlib import Path
            options = Path(persistent.temp_projects_directory) / "Test Project" / "game" / "test_updates.rpy"
            options.write_text("define build.include_update = True\n", encoding="utf-8")

        click "Build Distributions"
        click "Build Updates"
        click "Build"
        click "Continue"
        pause until "Return" timeout 180.0
        click "Return"

        assert eval check_dists_license()
        assert eval check_updates()
        assert eval check_web_keeps_updates()
        assert eval check_mobile_license()


    testcase choose_directory:
        description "The directory chooser starts in the current directory, which is kept if nothing is chosen."

        python:
            import renpy.pygame as pg

            current = persistent.projects_directory
            inside = os.path.join(current, "")
            chosen = os.path.join(current, "chosen")
            os.mkdir(chosen)
            missing = os.path.join(current, "missing")
            sdk_parent = os.path.dirname(os.path.abspath(config.renpy_base))
            failed = "The directory chooser failed."

        assert eval choose_directory_with([ chosen ], current) == ((chosen, False), inside, [ ])
        assert eval choose_directory_with([ chosen ], None) == ((chosen, False), None, [ ])
        assert eval choose_directory_with([ chosen ], missing) == ((chosen, False), None, [ ])

        # A relative path is made absolute, with the separators of the platform.
        python:
            old_cwd = os.getcwd()
            os.chdir(current)

            try:
                location = choose_directory_with([ chosen ], "./chosen")[1]
            finally:
                os.chdir(old_cwd)

        assert eval os.path.isabs(location) and os.path.samefile(location, chosen)
        assert eval location.endswith(os.sep) and (os.sep == "/" or "/" not in location)

        # Going up from a link leads to the parent of the directory it points to.
        if eval not renpy.windows:
            python:
                os.mkdir(os.path.join(chosen, "inner"))
                os.symlink(os.path.join(chosen, "inner"), os.path.join(current, "link"))
                location = choose_directory_with([ chosen ], os.path.join(current, "link", ".."))[1]

            assert eval os.path.samefile(location, chosen)

        # The user cancels, or the chooser fails.
        assert eval choose_directory_with([ ], current) == ((current, True), inside, [ ])
        assert eval choose_directory_with(pg.error("No chooser."), current) == ((current, True), inside, [ failed ])
        assert eval choose_directory_with(pg.error("No chooser."), None) == ((sdk_parent, True), None, [ failed ])


    testcase package_failures:
        assert eval check_package_failures()


    testcase choose_colors:
        click "Change/Update GUI"
        click "Choose new colors"
        click "Continue"
        click "Continue"

        click "Change/Update GUI"
        click "Regenerate the"
        click "Continue"


testcase android:
    enabled False

    $ _test.timeout = 60.0
    $ _test.maximum_framerate = False

    click "Tutorial"
    pause 0.5
    click "Android"

    # Download and install RAPT.
    if "Yes":

        click "Yes"
        click "Proceed"

    click "Install SDK"
    click "Yes" until "Continue"

    # We have to create the key.
    if "Cancel":
        type "Test Key"
        click "Continue"
        click "Continue"

    # Configure the application.
    click "Configure"

    $ _test.maximum_framerate = True

    keysym "K_BACKSPACE" repeat 30
    type "Ren'Py Tutorial"
    click "Continue"

    keysym "K_BACKSPACE" repeat 30
    type "Ren'Py Tutorial"
    click "Continue"

    keysym "K_BACKSPACE" repeat 30
    type "org.renpy.tutorial"
    click "Continue"

    keysym "K_BACKSPACE" repeat 30
    type "1.2.3"
    click "Continue"

    keysym "K_BACKSPACE" repeat 30
    type "10203"
    click "Continue"

    $ _test.maximum_framerate = False

    click "In landscape"
    click "Continue"

    click "Neither"
    click "Continue"

    click "No."
    click "Continue"

    click "Android 4.0"
    click "Continue"

    # Access the internet.
    click "No"
    click "Continue"

    # Build the package.
    click "Build Package"
    click "Continue"
