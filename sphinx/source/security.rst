Security
========

Games and Mods
--------------

Like all games and other software that you run on your computer, you should
only run a Ren'Py game if you trust the creator and everyone involved in
getting the game to you. Malicious software, including games written in
Ren'Py, can perform arbitrarily harmful actions on your computer, and can
even send information elsewhere.

This includes mods that involve changing a game or Ren'Py's source code -
if you don't trust the creator of the mod and everyone that brought it
to you, you should not apply the mod.

Save and Persistent Files
-------------------------

Ren'Py save files, including the ``persistent`` file, are created using
the Python pickle format. This file format is powerful enough that it
should be treated like software - if a malicious person can get you to
load a file they created, they can run arbitrary code on your computer.

It's best to treat save and persistent files as if the files contained
software, and only load them if you trust the creator of the file, and
everyone that brought it to you.

To reduce the risk of loading a malicious file, Ren'Py signs the save and
persistent files it creates with an ML-DSA-65 key kept on the player's
computer. A file is trusted if it is signed with a key from this computer,
a key the player chose to trust, or a key in :var:`config.save_token_keys`.
Ren'Py asks the player before loading a save file that isn't trusted, and
ignores persistent data that isn't, after :ref:`backing it up <persistent-backup>`.
Files are also signed with ECDSA, the only kind of signature written by
Ren'Py 7.6 through 7.8 and 8.1 through 8.6.2, and either signature is enough
for a file to be trusted. Setting :var:`config.save_token_ecdsa` to False stops
Ren'Py from writing and trusting ECDSA signatures. On the web, save files are
not checked.

Save and persistent files are not designed to be shared between players,
and so those files may contain information about you and your computer.
We recommend that you do not share save and persistent files with
other users.
