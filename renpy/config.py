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

# This is the config module, where game configuration settings are stored.
# This includes both simple settings (like the screen dimensions) and
# methods that perform standard tasks, like the say and menu methods.

from __future__ import division, absolute_import, with_statement, print_function, unicode_literals
from renpy.compat import PY2, basestring, bchr, bord, chr, open, pystr, range, round, str, tobytes, unicode  # *

from typing import Any, Optional, List, Callable


import collections
import os
import renpy

# Names in this module that are not configuration variables (imports, plus the functions added at the end of the
# file). They are never suggested for a misspelled config variable.
_not_variables: set[str] = set(globals())

# Configuration variables that are undocumented, and so are never suggested for a misspelled config variable. A
# variable is undocumented if config.<name> appears nowhere in the documentation, is not used by the default GUI or
# the bundled games and launcher, and is not widely used by games. Only undocumented variables within 8 edits of a
# documented variable are listed, as other names are not plausible typos for a documented variable.
# fmt: off
_undocumented: frozenset[str] = frozenset({
    "all_nodes_rollback", "allow_sysfonts", "allow_unfull_vpgrids", "atl_pos_only", "audio_directory",
    "auto_clear_screenshot", "auto_voice_predict_callback", "build_styles_callbacks", "character_callback_compat",
    "clear_lines", "commondir", "confirm_screen", "console_callback", "console_commands", "controller_repeat",
    "debug_equality", "default_developer", "default_keymap", "default_mouse_move", "default_shader",
    "default_sound_loop", "default_voice_sustain", "depth_size", "disable_file_pager", "disable_fullscreen_opt",
    "dynamic_images", "early_developer", "early_script_version", "editor", "editor_transient", "equal_mono",
    "expand_texture_bounds", "extra_savedirs", "fast_empty_window", "fast_skipping_callbacks", "fbo_size",
    "file_page_cols", "file_page_names", "file_page_rows", "force_archives", "framerate", "frames", "ftfont_scale",
    "game_menu", "game_menu_positions", "gl_enable", "gl_set_attributes", "gl_vsync", "has_afm", "has_cps",
    "has_joystick", "has_skipping", "has_transitions", "hash_seen", "hyperlink_callback", "hyperlink_focus",
    "hyperlink_sensitive", "hyperlink_styler", "idle_frame", "ignore_duplicate_labels", "image_buttons",
    "image_labels", "inspector", "joystick", "joystick_keys", "key_aliases", "label_properties", "line_log",
    "line_log_callbacks", "lint_ignore_replaces", "live2d_interpolate", "live2d_max_memory", "load_save_hover",
    "load_save_idle", "load_save_slots", "locked", "log_gl_extensions", "log_to_stdout", "logdir", "main_menu",
    "main_menu_ground", "main_menu_hotspots", "main_menu_idle", "main_menu_positions", "main_menu_selected",
    "map_pad_event", "max_fit_size", "max_mipmap_level", "menu_actions", "merge_uniforms", "mesh_pad_compat",
    "missing_hide", "missing_scene", "missing_show", "modal_blocks_timer", "module_version", "no_replay_seen",
    "nointeract_callbacks", "old_names", "old_say_args", "overlay_functions", "performance_test",
    "periodic_callback", "predict_callbacks", "predict_file_pages", "predict_screen_statements", "predict_screens",
    "predict_start_labels", "preferences", "preload_threads", "preserve_zorder", "profile_reload",
    "profile_screens", "profile_time", "profile_to_event", "raw_tracebacks", "recolor_sfonts", "reject_midi",
    "relative_spacing", "reload_menu", "renderer", "save_callbacks", "scene_uses_tag_layer", "screen_cache_size",
    "scrollbar_child_size", "scry_extend", "show_menu_enable", "skipping", "start_scene_black", "stderr_callbacks",
    "stdout_callbacks", "sticky_positions", "sync_server", "text_layout", "text_tokenizer", "textshaders",
    "time_format", "tl_directory", "translations", "translator", "transparent_tile", "tts_filter_tags",
    "tts_function", "tts_queue", "tts_voice_channels", "use_cpickle", "voice_mixers", "voice_tag_callback",
    "webaudio", "windows_icon",
})
# fmt: on

# Can we add more config variables?
locked = False

# The title of the game window.
window_title = None

# An image file containing the window icon image.
window_icon = None

# The same, but only used on MS windows.
windows_icon = None

# The width and height of the drawable area of the screen.
screen_width = 800
screen_height = 600

# Should sound be enabled?
sound = True

# Turns recoverable errors into fatal ones, so that the user can know
# about and fix them.
debug = False

# Ditto, but for sound operations
debug_sound = os.environ.get("RENPY_DEBUG_SOUND", False)

# Is rollback enabled? (This only controls if the user-invoked
# rollback command does anything)
rollback_enabled = True

# If the rollback is longer than this, we may trim it.
rollback_length = 128

# If set to True, clicking while in rollback will keep the roll forward
# buffer if the data has not changed.
keep_rollback_data = False

# If set to true, menus in fixed rollback will not have clickable
# options and a click anywhere or mouse wheel will roll forward.
fix_rollback_without_choice = False

# The maximum number of steps the user can rollback the game,
# interactively.
hard_rollback_limit = 100

# A list of functions returning lists of displayables that will be
# added to the end of the display list.
overlay_functions = []

# A list of Displayables that should always be added to the start
# of the scene list. (Mostly used for keymaps and the like.)
underlay = []

# True to enable profiling.
profile = False

# The directory save files will be saved to.
savedir = None

# The number of screens worth of images that are allowed to
# live in the image cache at once.
image_cache_size = None

# The size of the image cache, in megabytes.
image_cache_size_mb = 400

# The number of threads to use for parallel image decoding during preloading.
# Set to 0 for automatic (based on CPU count, capped as below and always leaving
# at least 2 free) or 1 to disable parallel decoding.
preload_threads = 0

# The maximum number of threads to use for preloading when the above is
# set to automatic.
preload_thread_autocap = 4

# The number of statements we will analyze when doing predictive
# loading. Please note that this is a total number of statements in a
# BFS along all paths, rather than the depth along any particular
# path. The current node is counted in this number.
predict_statements = 32

# Causes the contents of the image cache to be printed to stdout when
# it changes.
debug_image_cache = "RENPY_DEBUG_IMAGE_CACHE" in os.environ

# Should we allow skipping at all?
allow_skipping = True

# Should we allow fast skipping?
fast_skipping = False

# Are we currently skipping? If so, how fast?
# May be "slow", "fast", or None.
skipping: str | None = None

# The delay while we are skipping say statements.
skip_delay = 5

# basic: Archive files that are searched for images.
archives = []

# Searchpath.
searchpath = []

# If True, we will only try loading from archives.
# Only useful for debugging Ren'Py, don't document.
force_archives = False

# Used to control the software mouse cursor.
mouse = None

# The default sound playback sample rate.
sound_sample_rate = 48000

# The default fadeout used when playing or stopping audio.
fadeout_audio = 0.016

# The old name of config.fadeout_audio. Kept for compatibility, and used
# in 00compat.rpy.
fade_music = None

# Should the at list be sticky?
sticky_positions = False

# A list of all of the layers that we know about.
layers = ["master", "transient", "screens", "overlay"]

# A list of layers that should be cleared when we replace
# transients.
transient_layers = ["transient"]

# A list of layers that should be cleared when we recompute
# overlays.
overlay_layers = ["overlay"]

# A list of layers that should be cleared when we enter a
# new context.
context_clear_layers = ["screens", "top", "bottom"]

# A list of layers that are displayed atop all other layers, and do
# not participate in transitions.
top_layers = ["top"]

# Layers below all other layers, that do not participate in transitions.
bottom_layers = ["bottom"]

# Layers which will override the default layer for a tag while shown.
sticky_layers = ["master"]

# Layers not automatically added to a scene and inherently sticky,
# primarily for use with the Layer displayable.
detached_layers = []

# True if we want to show overlays during wait statements, or
# false otherwise.
overlay_during_with = True

# True if we want to allow the fast dissolve.
enable_fast_dissolve = True

# When using the keyboard to navigate, how much we penalize
# distance out of the preferred direction.
focus_crossrange_penalty = 1024

# If True, then we force all loading to occur before transitions
# start.
load_before_transition = True

# The keymap that is used to change keypresses and mouse events.
keymap = {}

# The default keymap, used when a binding isn't found in keymap.
default_keymap = {}

# Should we try to support joysticks?
joystick = True

# A list of functions that are called when an interaction is
# started or restarted.
interact_callbacks = []

# A list of functions that are called when an interaction is started.
start_interact_callbacks = []

# A list of functions that are called when a say statement
# is sustained.
say_sustain_callbacks = []

# A function that is called to see if say should allow
# itself to be dismissed.
say_allow_dismiss = None

# A function that is called to tokenize text.
text_tokenizer = None

# The number of characters per AFM time period.
afm_characters = 250

# The number of bonus characters to add to a string for afm.
afm_bonus = 25

# A function that must return True for afm mode to forward.
afm_callback = None

# The amount of time we delay before making an automatic
# choice from a menu. This can be used for making a demo version of a
# game. It should be set to None in a deployed game.
auto_choice_delay = None

# A map from font, bold, italic to font, bold, italic. This is used
# to replace (say) the italic version of a regular font with the regular
# version of an italic font.
font_replacement_map = {}

# A callback that is called when a with statement (but not
# the with clause of a say or menu statement) executes. If not None,
# it's called with a two arguments, the transition supplied to the
# with clause and the transition it is paired with. The latter is
# None except in the case of the implicit None transition produced
# by inline with statements.
with_callback = None

# The framerate limit, in frames per second.
framerate = 100

# The number of frames that Ren'Py has shown.
frames = 0

# NOT USED: A text editor that is launched at the location of the current
# statement.
editor = None  # os.environ.get('RENPY_EDITOR', None)

# NOT USED: Text editor, with arguments to reload or clobber the file - used,
# for example, to display traceback.txt.
editor_transient = None  # os.environ.get('RENPY_EDITOR_TRANSIENT', editor)

# NOT USED: The separator used between files in the text editor.
editor_file_separator = None  # os.environ.get('RENPY_EDITOR_FILE_SEPARATOR', '" "')

# Enable developer mode?
developer = False  # Changed to True or False in the init code.

# The value of developer requested by the creator (True, False, or "auto")
original_developer = False

# The default value of developer that's used when it's set to auto.
default_developer = False

# A logfile that logging messages are sent to.
log = None

# Clear config.log at startup
clear_log = False

# Lint hooks.
lint_hooks = []

# Hyperlink styler.
hyperlink_styler = None

# Hyperlink callback.
hyperlink_callback = None

# Hyperlink focus.
hyperlink_focus = None

# Should SFonts be recolored? internal.
recolor_sfonts = True

# Function that is called to layout text.
text_layout = None

# A callback that is called 20 times a second.
periodic_callback = None
periodic_callbacks = []

# Should we check that all style properties are in style_properties? (Internal)
check_properties = True

# If True, then we implicily do a with None after every interaction.
implicit_with_none = True

# A map from a layer to (x, y, w, h) tuples that the layer is clipped to.
layer_clipping = {}

# Should we disable the fullscreen optimization?
disable_fullscreen_opt = False

# Should we reject midi files?
reject_midi = True

# Default character callback.
character_callback = None

# Character callback list.
all_character_callbacks = []

# Should autsave be enabled?
has_autosave = True

# The number of autosave slots we have.
autosave_slots = 10

# How often do we autosave. (Number of interactions, sort of.)
autosave_frequency = int(os.environ.get("RENPY_AUTOSAVE_FREQUENCY", "200"))

# The callback that is used by the scene statement.
scene = None

# The callback that is used by the show statement.
show = None

# The callback that is used by the hide statement.
hide = None

# Python 2.x only: Should we use cPickle or pickle for load/save?
use_cpickle = True

# The function to call as the inspector.
inspector = None

# Should we reject backslashes in filenames?
reject_backslash = True

# Hide the mouse.
mouse_hide_time = 30

# Called when we can't load an image.
missing_image_callback = None

# Called to filter text in the say and menu statements.
say_menu_text_filter = None
say_menu_text_filters = []

# Should menu text be filtered by say_menu_text_filter and say_menu_text_filters?
use_menu_text_filter = True

# Used to replace one label with another.
label_overrides = {}

# Called to get the extra_info for an auto_save.
auto_save_extra_info = None

# The directory (underneath ~/RenPy, ~/Library/RenPy, or ~/.renpy) where the
# game-specific data is saved.
save_directory = None  # type: str|None

# These are used to deal with the case where a picture is missing.
missing_scene = None
missing_show = None
missing_hide = None

# This is called when control is transferred to a label. (label_callbacks is
# kept as an old name for label_callbacks.)
label_callback = None
label_callbacks = []

# A function that is called when the window needs to be shown.
empty_window = None

# A list of functions that are called when the window is shown.
window_overlay_functions = []

# Do we support right-to-left languages?
rtl = True

# A callback for file opening.
file_open_callback = None

# The size of screenshot thumbnails. (Redefined in common/)
thumbnail_width = 256
thumbnail_height = 144

# The end game transition.
end_game_transition = None

# The default transform.
default_transform = None

# Should we use the child position?
transform_uses_child_position = True

# The action to use when it's time to quit.
quit_action = None

# If not None, a rectangle giving the area of the screen to crop the
# screenshots to.
screenshot_crop = None

# Various directories.
gamedir = ""
basedir = ""
renpy_base = ""
commondir = None  # type: Optional[str]
logdir = None  # type: Optional[str] # Where log and error files go.

# Should we enable OpenGL mode?
gl_enable = True

# A list of callbacks that are called by renpy.mode.
mode_callbacks = []

# Should MoveTransition take offsets into account?
movetransition_respects_offsets = True

# Do we care about the pos and anchor attributes of an ImageReference's
# style?
imagereference_respects_position = False

# Do we want to try to pretend to be android?
simulate_android = False

# Do we want to enable imagemap caching?
imagemap_cache = True

# Callbacks that are called in order to predict images.
predict_callbacks = []

# No longer used.
expensive_predict_callbacks = []

# Should screens be predicted?
predict_screens = True

# Should shaders be predicted?
predict_shaders = True

# Should we use the new choice screen format?
choice_screen_chosen = True

# Should the narrator speak menu labels?
narrator_menu = True

# A list of screen variants to use.
variants = [None]  # type: List

# A function from (auto_parameter, variant) -> displayable.
imagemap_auto_function = None

# Should we keep the running transform when we merely change the image?
keep_running_transform = True

# Should we use image attributes?
image_attributes = True

# Should we use the new version of the character image argument?
new_character_image_argument = True

# A transition that is performed when a say statement has an image attribute
# corresponding to a shown image.
say_attribute_transition = None

# The layer the say_attribute_transition runs on.
say_attribute_transition_layer = None

# What is the name and version of this game?
name = ""
version = ""

# Should we log?
log_enable = True

# Should we log text overflows?
debug_text_overflow = False

# Should underfull grids raise an exception?
allow_underfull_grids = True

# Should we save the window size in the preferences?
save_physical_size = True

# Do we use new text substitutions?
new_substitutions = True

# Do we use old text substitutions?
old_substitutions = True

# The graphics renderer we use. (Ren'Py sets this.)
renderer = "auto"

# The translator to use, if any. (Not used anymore.)
translator = None

# Should we use the old, broken line spacing code?
broken_line_spacing = False

# A list of callbacks that are called after each non-init-phase python
# block.
python_callbacks = []

# If true, we dump information about a save upon save.
save_dump = False

# Same as save_dump, but only triggers when the save fails.
failed_save_dump = True

# Can we resize a gl window?
gl_resize = True

# Removed.
change_language_callbacks = []

# The translation directory.
tl_directory = "tl"

# Key repeat timings. A tuple giving the initial delay and the delay between
# repeats, in seconds.
key_repeat = (0.3, 0.03)

# A callback that is called with the character's voice_tag.
voice_tag_callback = None

# A list of callbacks that can be used to add JSON to save files.
save_json_callbacks = []

# The duration of a longpress, in seconds.
longpress_duration = 0.5

# The radius the longpress has to remain within, in pixels.
longpress_radius = 15

# How long we vibrate the device upon a longpress.
longpress_vibrate = 0.1

# A list of callbacks that are called before each statement, with the name
# of the statement.
statement_callbacks = []

# A list of file extensions that are blacklisted by autoreload.
autoreload_blacklist = [".rpyc", ".rpymc", ".rpyb", ".pyc", ".pyo"]

# A list of python modules that should be reloaded when appropriate.
reload_modules = []

# The layer dialogue is shown on, or None to use the screen's layer.
say_layer: str | None = None

# The layer the choice screen is shown on, or None to use the screen's layer.
choice_layer: str | None = None

# The layer the NVL choice screen is shown on, or None to use the screen's layer.
nvl_choice_layer: str | None = None

# If true, we will not use the .report_traceback method to produced
# prettier tracebacks.
raw_tracebacks = "RENPY_RAW_TRACEBACKS" in os.environ

# A function to process texts which should be spoken
tts_function = None

# Channels that stop voice playback.
tts_voice_channels = ["voice"]

# The number of copies of each screen to keep in the screen cache.
screen_cache_size = 4

# A callback that adjusts the physical size of the screen.
adjust_view_size = None

# True if we should autosave when a choice occurs.
autosave_on_choice = True

# True if we should autosave when the player has input something.
autosave_on_input = True

# A list of channels we should emphasize the audio on.
emphasize_audio_channels = ["voice"]

# What we should lower the volume of non-emphasized channels to.
emphasize_audio_volume = 0.8

# How long we should take to raise and lower the volume when emphasizing
# audio.
emphasize_audio_time = 0.5

# Should we transition screens, or always use their new states.
transition_screens = True

# A function that given the current statement identifier, returns a list
# of statement identifiers that should be predicted.
predict_statements_callback = None

# Should we use hardware video on platforms that support it?
hw_video = False

# A function to use to dispatch gestures.
dispatch_gesture = None

# The table mapping gestures to events used by the default function.
gestures = {
    "s_n_e_s_w": "progress_screen",
    "n_e_s_w": "progress_screen",
    "ne_se": "accessibility",
    "nw_sw": "accessibility",
}

# Sizes of gesture components and strokes, as a fraction of screen_width.
gesture_component_size = 0.05
gesture_stroke_size = 0.2

# Should we log to stdout rather than files?
log_to_stdout = bool(int(os.environ.get("RENPY_LOG_TO_STDOUT", "0")))

# new-style custom text tags.
custom_text_tags = {}

# Same, but for ones that are empty.
self_closing_custom_text_tags = {}

# A function that given the text from a TEXT token, returns a replacement text.
replace_text = None

# A function that is called when a label is missing.
missing_label_callback = None

# Should show preserve zorder when not explicitly set?
preserve_zorder = True

# The set of names to ignore.
lint_ignore_replaces = ["help", "quit", "_confirm_quit"]

# How long should the presplash be kept up for?
minimum_presplash_time = 0.0

# Should Ren'Py use nearest-neighbor filtering by default.
nearest_neighbor = False

# Should Ren'Py use the drawable resolution at all? (For RTT, Text, etc?)
use_drawable_resolution = bool(int(os.environ.get("RENPY_USE_DRAWABLE_RESOLUTION", "1")))

# Should text layout occur at drawable resolution?
drawable_resolution_text = bool(int(os.environ.get("RENPY_DRAWABLE_RESOLUTION_TEXT", "1")))

# Should we fill the virtual-resolution text box?
draw_virtual_text_box = bool(int(os.environ.get("RENPY_DRAW_VIRTUAL_TEXT_BOX", "0")))

# Bindings of gamepad buttons.
pad_bindings = {}

# A list of pygame events that should be enabled in addition to the standard
# events.
pygame_events = []

# A function that is used to map a gamepad event into a list of Ren'Py
# events.
map_pad_event = None

# This is called when a replay finishes.
after_replay_callback = None

# Should Ren'Py wrap shown transforms in an ImageReference?
wrap_shown_transforms = True

# A list of prefixes Ren'Py will search for assets.
search_prefixes = [""]

# Should Ren'Py clear the database of code lines?
clear_lines = True

# Special namespaces for define and default.
special_namespaces = {}

# Should Ren'Py log lines?
line_log = False

# Should Ren'Py process dynamic images?
dynamic_images = True

# Should Ren'Py save when the mobile app may terminate?
save_on_mobile_background = True

# Should Ren'Py quit on mobile background?
quit_on_mobile_background = False

# Should Ren'Py pass the raw joystick (not controller) events.?
pass_joystick_events = False

# Should Ren'Py pass the controller events?
pass_controller_events = False

# A list of screens that should be shown when the overlay is enabled.
overlay_screens = []

# A list of screens that should always be shown.
always_shown_screens = []

# A map from tag to the default layer that tag should be displayed on.
tag_layer = {}

# The default layer for tags not in tag_layer.
default_tag_layer = "master"

# A map from tag to the default transform that's used for that tag.
tag_transform = {}

# A map from the tag to the default zorder that's used for that tag.
tag_zorder = {}

# The width of lines logged with renpy.log.
log_width = 78

# The size of the rollback side, as a fraction of the screen.
rollback_side_size = 0.2

# If dpi_scale is less than this, make it 1.0.
de_minimus_dpi_scale = 1.0

# Not used.
windows_dpi_scale_head = 1.0

# Should rollback_side be enabled?
enable_rollback_side = True

# The default contents of the replay scope.
replay_scope = {"_game_menu_screen": "preferences"}

# The mixer to use for auto-defined movie channels.
movie_mixer = "music"

# Auto audio channels. A map from base name to:
# * mixer
# * file prefix
# * file suffix
auto_channels = {"audio": ("sfx", "", "")}

# The channel used by renpy.play.
play_channel = "audio"

# An image attribute that is added when the character is speaking, and
# removed when the character is not.
speaking_attribute = None

# How many elements need to be in a list before we compress it for rollback.
list_compression_length = 25

# How many elements of history are kept. None to disable history.
history_length = None

# History callbacks that annotate additional information onto the History
# object.
history_callbacks = []

# Should we add the current dialogue to the history?
history_current_dialogue = True

# Should we use the new order for translate blocks?
new_translate_order = True

# Should we defer style execution until translate block time?
defer_styles = False

# A list of stores that should be cleaned on translate.
translate_clean_stores = []

# A list of additional script files that should be translated.
translate_files = []

# A list of files for which ##<space> comment sequences should also be
# translated.
translate_comments = []

# Should we try detect user locale on first launch?
enable_language_autodetect = False

# A function from (locale, region) -> existing language.
locale_to_language_function = None

# The table used by the default locale_to_language_function.
locale_to_language_map: dict[str, str] = {}

# Should we pass the full argument list to the say screen?
old_say_args = False

# The text-to-speech voice.
tts_voice = None

# The maximum size of xfit, yfit, first_fit, etc.
max_fit_size = 8192

# Should the window max size be enforced?
enforce_window_max_size = True

# The max priority to translate to.
translate_launcher = False

# A map from language to a list of callbacks that are used to help set it
# up.
language_callbacks = collections.defaultdict(list)

# A function that is called to init system styles.
init_system_styles = None

# Callbacks that are called just before rebuilding styles.
build_styles_callbacks = []

# Should movie displayables be given their own channels?
auto_movie_channel = True

# Should we ignore duplicate labels?
ignore_duplicate_labels = False

# A list of callbacks when creating a line log entry.
line_log_callbacks = []

# A list of screens for which screen profiling should be enabled.
profile_screens = []

# Should Ren'Py search for system fonts.
allow_sysfonts = False

# Should Ren'Py tightly loop during fadeouts? (That is, not stop the fadeout
# if it reaches the end of a track.)
tight_loop_default = True

# Should Ren'Py apply style_prefix to viewport scrollbar styles?
prefix_viewport_scrollbar_styles = True

# These functions are called to determine if Ren'Py needs to redraw the screen.
needs_redraw_callbacks = []

# Should a hyperlink inherit the size of the text its in?
hyperlink_inherit_size = True

# A list of callbacks that are called when a line is printed to stdout or
# stderr.
stdout_callbacks = []
stderr_callbacks = []

# Should ATL automatically cause polar motion when angle changes.
automatic_polar_motion = True

# Functions that are called to generate lint stats.
lint_stats_callbacks = []

# Should we apply position properties to the side of a viewport?
position_viewport_side = True

# Things that can be given properties via Character.
character_id_prefixes = []

# Should {nw} wait for voice.
nw_voice = True

# If not None, a function that's used to process say arguments.
say_arguments_callback = None  # type: Callable|None

# Should we show an atl interpolation for one frame?
atl_one_frame = True

# Should function statements in ATL block fast-forward?
atl_function_always_blocks = False

# Should we keep the show layer state?
keep_show_layer_state = True

# A list of callbacks that are called when fast skipping happens.
fast_skipping_callbacks = []

# Should the audio periodic callback run in its own thread.
audio_periodic_thread = True
if renpy.emscripten:
    audio_periodic_thread = False

# A list of fonts to preload on Ren'Py startup.
preload_fonts = []

# Should Ren'Py process multiple ATL events in a single update?
atl_multiple_events = True

# A callback that's called when checking to see if a file is loadable.
loadable_callback = None

# How many frames should be drawn fast each time the screen needs to be
# updated?
fast_redraw_frames = 12

# The color passed to glClearColor when clearing the screen.
gl_clear_color = "#000"

# Screens that are updated once per frame rather than once per interaction.
per_frame_screens = []

# How long we store performance data for.
performance_window = 5.0

# How long does a frame have to take (to the event) to trigger profiling.
profile_time = 1.0 / 50.0

# What event do we check to see if the profile needs to be printed?
profile_to_event = "flip"

# Should unhandled events be ignored?
fast_unhandled_event = True

# Should a fast path be used when displaying empty windows.
fast_empty_window = True

# Should all nodes participate in rollback?
all_nodes_rollback = False

# Should Ren'Py manage GC itself?
manage_gc = True

# Default thresholds that apply to garbage collection.
gc_thresholds = (25000, 10, 10)

# The threshold for a level 0 gc when we have the time.
idle_gc_count = 2500

# Should we print unreachable.
gc_print_unreachable = "RENPY_GC_PRINT_UNREACHABLE" in os.environ

# The first frame that we consider to be "idle", so we can do gc and
# prediction.
idle_frame = 4

# Does taking the transform state go through image reference targets?
take_state_from_target = False

# Does ui.viewport set the child_size if not set?
scrollbar_child_size = True

# Should surfaces be cached?
cache_surfaces = False

# Should we optimize textures by taking the bounding rect?
optimize_texture_bounds = True

# Should we predict everything in a ConditionSwitch?
conditionswitch_predict_all = False

# Transform events to deliver each time one happens.
repeat_transform_events = ["show", "replace", "update"]

# How many statements should we warp through?
warp_limit = 1000

# Should dissolve statements force the use of alpha.
dissolve_force_alpha = True

# A map from a displayable prefix to a function that returns a displayable
# corresponding to the argument.
displayable_prefix = {}

# Should we re-play a movie when it's shown again.
replay_movie_sprites = True

# A callback that is called when entering a new context.
context_callback = None

# Should we reject . and .. in filenames?
reject_relative = True

# The prefix to use on the side image.
side_image_prefix_tag = "side"

# Do the say attributes of a hidden side image use the side image tag?
say_attributes_use_side_image = True

# Does the menu statement show a window by itself, when there is no caption?
menu_showed_window = False

# Should the menu statement produce actions instead of values?
menu_actions = True

# Should disabled menu items be included?
menu_include_disabled = False

# Should we report extraneous attributes?
report_extraneous_attributes = True

# Should we avoid playing non-loooped music when skipping?
skip_sounds = False

# Should we lint screens without parameters?
lint_screens_without_parameters = True

# If not None, a function that's used to process and modify menu arguments.
menu_arguments_callback = None  # type: Callable|None

# Should Ren'PY automatically clear the screenshot?
auto_clear_screenshot = True

# Should Ren'Py allow duplicate labels.
allow_duplicate_labels = False

# A map of font transform name to font transform function.
font_transforms = {}

# A scaling factor that is applied to a truetype font.
ftfont_scale = {}

# This is used to scale the ascent and descent of a font.
ftfont_vertical_extent_scale = {}

# The default shader.
default_shader = "renpy.geometry"

# If True, the volume of a channel is kept while the channel is muted.
preserve_volume_when_muted = True


# Documented in Sphinx.
def say_attribute_transition_callback(*args):
    return renpy.config.say_attribute_transition, renpy.config.say_attribute_transition_layer


# Should say_attribute_transition_callback take attrs?
say_attribute_transition_callback_attrs = True

# The function used by renpy.notify
notify = None

# Should Ren'Py support a SL2 keyword after a Python statement?
keyword_after_python = False

# A label Ren'Py should jump to if a load fails.
load_failed_label = None

# If true, Ren'Py distributes mono to both stereo channels. If false,
# it splits it 50/50.
equal_mono = True

# If True, renpy.input will always return the default.
disable_input = False

# If True, the order of substrings in the Side positions will
# also determine the order of their render.
keep_side_render_order = True

# Should this game enable and require gl2?
gl2 = True

# Does this game use the depth buffer? If so, how many bits of depth should
# it use?
depth_size = 24

# A list of screens to remove when the context is copied.
context_copy_remove_screens = ["notify"]

# An exception handling callback.
exception_handler: Callable[[renpy.error.TracebackException], bool] | None = None

# If True, the exception screen offers the Ignore button for exceptions that occur during the init phase.
init_exception_ignore: bool = False

# A label to jump to if return fails.
return_not_found_label = None

# A list of (regex, autoreload function) tuples.
autoreload_functions = []

# A list of voice mixers (that should not be dropped when self voicing is
# enabled).
voice_mixers = ["voice"]

# Should the text alignment pattern be drawn?
debug_text_alignment = False

# Init blocks taking longer than this amount of time to run are
# reported to log.txt.
profile_init = 0.25

# Should live2d interpolate movements?
live2d_interpolate = False

# A list of text tags with contents that should be filtered by the TTS system.
tts_filter_tags = ["noalt", "rt", "art"]

# A function that merges uniforms together. This is a map from uniform name
# to a function that takes the two values and merges them.
merge_uniforms = {}

# Does the side image required an attribute to be defined?
side_image_requires_attributes = True

# What is the max mipmap level?
max_mipmap_level = 1000

# Should we show the touch keyboard outside of emscripten/touch.
touch_keyboard = os.environ.get("RENPY_TOUCH_KEYBOARD", False)

# The size of the framebuffer Ren'Py creates, which doubles as the
# largest texture size.
max_texture_size = (4096, 4096)
fbo_size = max_texture_size

# Names to ignore the redefinition of.
lint_ignore_redefine = ["gui.about"]

# A list of functions that are called when Ren'Py terminates.
quit_callbacks = []

# The steam_appid, if known. This needs to be set here since it is loaded
# very early.
steam_appid = None

# How long between when the controller is pressed and the first repeat?
controller_first_repeat = 0.25

# How long between repeats?
controller_repeat = 0.05

# The states that repeat.
controller_repeat_states = {"pos", "neg", "press"}

# If True, the side image will only be shown if an image with the same tag
# is not shown.
side_image_only_not_showing = False

# How much should the texture bounds be expanded by? This allows the mipmaps
# to properly include
expand_texture_bounds = 8

# Should time events be modal?
modal_timeevent = False

# This exists for debugging Ren'Py.
gl_set_attributes = None

# The blacklist of controllers with known problems.
controller_blocklist = [
    "030000006d0400000000",  # Razer Xbox 360 Controller (#4622)
]

# Should other textures be mipmapped by default?
mipmap = True

# Should dissolve transitions be mipmapped by default?
mipmap_dissolves = False

# Should movies be mipmapped by default?
mipmap_movies = False

# Should text be mipmapped by default?
mipmap_text = False

# Should the screensaver be allowed?
allow_screensaver = True

# The amount of time to spend fading in and out music when the context changes.
context_fadein_music = 0
context_fadeout_music = 0

# Should it be possible to dismiss blocking transitions that are not part of
# a with statement?
dismiss_blocking_transitions = True

# Should GL extensions be logged to log.txt
log_gl_extensions = False

# Should GL shaders be logged to log.txt
log_gl_shaders = False

# Should GL shader program binaries be cached?
gl_program_cache = False

# The GLSL dialect shader parts are written in when they don't pass glsl to
# renpy.register_shader. 300 selects GLSL ES 3.00 and 100 selects GLSL ES
# 1.00. Games declaring compatibility with 8.5 or earlier get 100. When this
# is 300, a part that doesn't pass glsl but uses a construct only found in
# GLSL ES 1.00 (such as attribute, varying, or gl_FragColor) is treated as
# being written in GLSL ES 1.00.
glsl_version = 300

# OpenGL Blend Funcs
gl_blend_func = {}

# Should we pause immediately after a rollback?
pause_after_rollback = False

# The default perspective.
perspective = (100.0, 1000.0, 100000.0)

# Does the scene clear the layer at list?
scene_clears_layer_at_list = True

# The mouse displayable, if any. Can be a displayable, or a callable that
# return a displayable.
mouse_displayable = None

# The default bias for the GL level of detail.
gl_lod_bias = -0.6

# A dictionary from a tag (or None) to a function that adjusts the attributes
# of that tag.
adjust_attributes = {}

# A dictionary from a tag to a function that produces default attributes
# for that tag.
default_attribute_callbacks = {}

# The compatibility mode for who/what substitutions.
# 0: ver < 7.4
# 1: 7.4 <= ver <= 7.4.4
# 2: ver >= 7.4.5
who_what_sub_compat = 2

# Compat for {,x,y}minimum when applied to side.
compat_viewport_minimum = False

# Should webaudio be used on the web platform?
webaudio = True

# A list of audio types that are required to fully enable webaudio.
webaudio_required_types = ["audio/ogg", "audio/mpeg"]

# If not None, a callback that can be used to alter audio filenames.
audio_filename_callback = None

# Should minimums be adjusted when x/yminimum and x/ymaximum are both floats?
adjust_minimums = True

# Should ATL start on show?
atl_start_on_show = True

# Should the default input caret blink ?
input_caret_blink = 1.0

# The channel movies with play defined play on.
single_movie_channel = None

# Should Ren'Py raise exceptions when finding an image?
raise_image_exceptions = None

# Should the size transform property only accept numbers of pixels ?
relative_transform_size = True

# Should tts of layers be from front to back?
tts_front_to_back = True

# Should tts invocations be queued (default) or cancel each other out (legacy)?
tts_queue = True

# Should images without explicit alt text be announced with their tag and attribute names?
auto_image_alt = False

# Should screen reader voicing be automatically enabled if an active screen reader is detected?
auto_screenreader_voicing = True

# Should live2d loading be logged to log.txt
log_live2d_loading = False

# Should Ren'Py debug prediction?
debug_prediction = "RENPY_DEBUG_PREDICTION" in os.environ

# Should mouse events that cause a window to gain focus be passed through.
mouse_focus_clickthrough = False

# Should the current displayable always run its unfocus handler, even when
# focus is taken away by default.
always_unfocus = True

# A list of callbacks that are called when the game exits.
at_exit_callbacks = []

# Should character statistics be included in the lint report
# when config.developer is true?
lint_character_statistics = True

# Should vpgrids be allowed to raise under/overfull errors ?
allow_unfull_vpgrids = False

# Should vbox and hbox skip non-visible children?
box_skip = True

# What should be the default value of the crop_relative tpref ?
crop_relative_default = True

# A list of functions that are called when a character is called with
# interact=False
nointeract_callbacks = []

# Should the full size of the screen be offered to a LayeredImage?
layeredimage_offer_screen = True

# Should RawAttributeGroup use binary search?
layeredimage_auto_optimization = False

# The default for rolling forward in call screen.
call_screen_roll_forward = False

# A function that's called with ("", interact=False) when no window is
# displayed during a choice menu.
choice_empty_window: Callable[..., Any] | None = None

# The encoding that's used by renpy.open_file by default. False
# means to use binary mode.
open_file_encoding = os.environ.get("RENPY_OPEN_FILE_ENCODING", False)

# A callback that can modify the gl2 window flags.
gl2_modify_window_flags = None

# Should the skip key (ctrl) function during text?
skip_during_text = False

# An alternate path to use when uneliding. (Mostly used by the launcher to enable
# the style inspector.)
alternate_unelide_path = None

# Should modal block pause?
modal_blocks_pause = True

# Should modal block timers?
modal_blocks_timer = False

# The range, in decibels, of the volume mixers.
volume_db_range = 40

# An alias -> font map.
font_name_map = {}

# Do we treat float values for spacing as relative values ?
relative_spacing = True

# Autosave callback.
autosave_callback = None

# The radius the mouse has to move before triggering a viewport drag.
viewport_drag_radius = 10

# A list of callbacks that are called when the scene statement or renpy.scene
# function is run.
scene_callbacks = []

# The physical width and height of the game window. If None, the window defaults
# to config.screen_width and config.screen_height.
physical_width = None
physical_height = None

# If true, lenticular brackets can be used to encode ruby text.
lenticular_bracket_ruby = True

# If true, the web implementation of renpy.input will be used.
web_input = True

# Aliases for the keys on the numeric keypad, to make them easier to write as keysyms.
key_aliases = {
    "KP_HOME": "nonum_K_KP7",
    "KP_UP": "nonum_K_KP8",
    "KP_PAGEUP": "nonum_K_KP9",
    "KP_LEFT": "nonum_K_KP4",
    "KP_RIGHT": "nonum_K_KP6",
    "KP_END": "nonum_K_KP1",
    "KP_DOWN": "nonum_K_KP2",
    "KP_PAGEDOWN": "nonum_K_KP3",
    "KP_INSERT": "nonum_K_KP0",
    "KP_DELETE": "nonum_K_KP_PERIOD",
    "KP_0": "num_K_KP0",
    "KP_1": "num_K_KP1",
    "KP_2": "num_K_KP2",
    "KP_3": "num_K_KP3",
    "KP_4": "num_K_KP4",
    "KP_5": "num_K_KP5",
    "KP_6": "num_K_KP6",
    "KP_7": "num_K_KP7",
    "KP_8": "num_K_KP8",
    "KP_9": "num_K_KP9",
    "KP_PERIOD": "num_K_KP_PERIOD",
    "KP_DIVIDE": "K_KP_DIVIDE",
    "KP_MULTIPLY": "K_KP_MULTIPLY",
    "KP_MINUS": "K_KP_MINUS",
    "KP_PLUS": "K_KP_PLUS",
    "KP_ENTER": "K_KP_ENTER",
    "KP_EQUALS": "K_KP_EQUALS",
}

# Additional save token keys that are added to the list of save verification
# tokens. This lets the game's creator distribute blessed save files.
save_token_keys = []

# True if ECDSA signatures, which are the ones versions of Ren'Py before ML-DSA support use, are accepted and written
# along with the ML-DSA ones, and existing saves and persistent data are upgraded once to have ML-DSA signatures. If
# False, only ML-DSA signatures are used, and existing files are not upgraded.
save_token_ecdsa = True

# The amplitude of the viewport inertia. Tis is
viewport_inertia_amplitude = 20.0

# The time constant of the viewport flick gesture. This controls how quickly the
# flick gesture decays.
viewport_inertia_time_constant = 0.325

# A list of callbacks that are executed after the default statements have
# run.
after_default_callbacks = []

# Are parsing errors raised when conflicting transform or style properties are
# set simultaneously?
# Set to True in the default GUI.
check_conflicting_properties = False

# A list of extra save directories. Strings giving the full paths.
extra_savedirs = []

# The text-to-speech dictionary. A list of [ (RegEx|String, String) ] pairs.
tts_substitutions = []

# The base URL where unpacked web videos can be found.
web_video_base = "./game"

# Used to disable scrying extend, if someone runs into a problem with it.
scry_extend = True

# Should Ren'Py check for duplicate translate None statements?
check_translate_none = True

# Like developer, but available at the end of python early blocks.
early_developer = False

# A function that returns the autosave prefix.
autosave_prefix_callback = None

# Compatibility for c492f2f8e6de57b2740fa5d00566f445124caaba.
at_transform_compare_full_context = False

# A list of callbacks when the display starts.
display_start_callbacks = []

# If not None, the requested size of the audio device buffer, in sample frames.
sound_buffer_size = None

# If True, the default volumes are considered to be quadratic.
quadratic_volumes = False

# If true, fades will be linear rather than logarithmic.
linear_fades = False

# Classes that used to participate in rollback, but no longer do.
ex_rollback_classes = []

# Should we revert to the old behavior of box_reverse?
simple_box_reverse = False

# Should we revert to the right/bottom-alignment for non-simple reversed boxes?
box_reverse_align = False

# If True, positional-only parameters are allowed in ATL transform signatures.
atl_pos_only = False

# If True, positional-only parameters in ATL transform signatures are treated as pos-or-keyword.
atl_pos_only_as_pos_or_kw = False

# A map from font name to the hinting for the font.
font_hinting = {None: "auto"}

# Should ATL interpolation handle mixed position types,
# at the cost of returning instances of the position type ?
mixed_position = True

# Should text interpolations be treated as Python expressions?
interpolate_exprs = True

# Should we execute costly tasks which are
# avoidable when not generating the documentation ?
generating_documentation = False

# Is the user allowed to save, or to see the existing save files?
save = True

# Should the persistent file be updated?
save_persistent = True

# Should new drags be added to the top of a drag group.
drag_group_add_top = True

# Should loading of tl scripts be deferred?
defer_tl_scripts = False

# Should transitions take placement from child displayables?
transitions_use_child_placement = True

# Which transform events should containers pass to their children?
containers_pass_transform_events = {"hover", "idle", "insensitive", "selected_hover", "selected_idle"}

# Should the say screens be given the replace event for the second and
# later pauses?
say_replace_event = True

# Will screens never cancel hide and replace events?
screens_never_cancel_hide = True

# A list of transforms that are applied to entire layers.
layer_transforms = {}

# True if xfill or yfill can cause a window to shrink.
fill_shrinks_frame = False

# Set this to true to log events to log.txt.
log_events = os.environ.get("RENPY_LOG_EVENTS", False)

# Callbacks to run just before python exits.
python_exit_callbacks = []

# Should exceptions be raised if an image fails to load.
raise_image_load_exceptions = None

# A map from name to text shader object.
textshaders = {}  # type: dict[str, renpy.text.shader.TextShader]

# A map from names to functions that return text shaders.
textshader_callbacks = {}  # type: dict[str, Callable[[], str]]

# The default textshader
default_textshader = None  # type: str | None

# A function that is called with a tuple of shader parts, and returns a tuple of shader parts.
shader_part_filter = None  # type: Optional[Callable[[tuple[str]], tuple[str]]]

# Should munging occur everywhere in strings.
munge_in_strings = True

# The version of the character callback.
character_callback_compat = None

# A list of who arguments to translate that will not be translated.
translate_ignore_who = []

# The layer built-in screens exist on.
interface_layer = "screens"

# Should Transform crop be limited to the width and height of the image being cropped?
limit_transform_crop = False

# Should as dissolve shrink to the size of the smallest child?
dissolve_shrinks = False

# Should arabic presentations forms be reversed to base forms?
reverse_arabic_presentation_forms = True

# Should the script be compiled with from future import annotations?
future_annotations = False

# Marking labels, images and audio in replays as seen is not allowed.
no_replay_seen = False

# Should we use pre-8.4 show expression behavior?
old_show_expression = False

# Callbacks that give the translation system more strings to translate.
translate_additional_strings_callbacks = []

# Should Ren'Py keep and existing screenshot when entering a menu.
keep_screenshot_entering_menu = False

# Should Ren'Py hash seen statements and tlids?
hash_seen = True

# A function that is called whenever persistent data is loaded.
persistent_callback = None

# Aliases for character names in the linter character statistics view
lint_show_names = False

# Should label callbacks be called for creator-defined statements?
cds_label_callbacks = True

error_suggestion_handlers: dict[type[BaseException], Callable[[Any], str | None]] = {}
"""
Dictonary from exception type to a function that takes an exception that
occurred and returns a string with suggestion to add to the exception message
or None if no suggestion is available.
"""

auto_voice_predict_callback: Callable[[str], None] | None = None
"""
A callback that is called when an auto-voice prediction is made.
These are called with the voice tag of the character.
"""

clear_history_on_language_change: bool = True
"""
Should the history be cleared when the language changes?
"""

automatic_oversampling: int | None = 4
"""
The highest automatic oversampling level that will be used. If None, automatic
oversampling is disabled.
"""

web_unload_music: float | None = None
"""
If not None, the time in seconds before the music is unloaded when downloaded as part of a web build.
"""

mesh_pad_compat: bool = False
"""
Should mesh pad work the way it did before 8.4? (That is, it shifts things to the right/down by pad_left/pad_top.)
"""

blur_virtual_pixels: bool = True
"""
If True, the blur transform property is measured in virtual pixels, so it keeps its strength relative to the game when
the window is resized. If False, it's measured in drawable pixels, as it was in Ren'Py 8.5 and earlier.
"""

mesh_oversample: float = 8.0
"""
Determines how much mesh textures can be oversampled by. This, in turn, controls the maximum amount a mesh can be scaled up by before it introduces additional blurriness.
"""

emscripten_preload_timeout: float | None = 5.0
"""
After this many second without being able to preload, the emscripten port will cause a preload even if doing
so might cause a framerate stutter.
"""

adjust_audio_amplitude: float = 1.0
"""
Adjusts the amplitude of all audio played back by multiplying it by this value.
"""

zoom_zaxis: bool = True
"""
If True, zooms will apply to the z-axis as well as the x and y axes.
"""

context_callbacks: list[Callable[[], None]] = []
"""
A list of callbacks that are called when entering a new context.
"""

live2d_max_memory: int = 32 * 1024 * 1024
"""
The maximum amount of memory, in bytes, that can be used by live2d and models on the web platform.
"""

gl_vsync: bool = True
"""
If True, Ren'Py will attempt to enable vsync when creating the OpenGL context. If False, vsync will be disabled.
This is mostly intended to be set by renpy.test to disable vsync during tests.
"""

persist_after_tests: bool = False
"""
If False, Ren'Py quits once the tests run by the test command finish. If True, the game keeps running and accepts
player input. The --persist and --nopersist options of the test command override this.
"""

tracesave_screenshot: bool = True
"""
If True, trace saves will include a screenshot of the game at the time of the save.
"""

maximum_embiggens: bool = True
"""
If True, the xmaximum and ymaximum properties can increase the space offered of a displayable beyond what
is offered by its container.
"""

extend_like_characters: set[str] = {"extend"}
"""
A set of character names that will be treated like the "extend" character for the purpose of dialogue export.
"""

tlid_only_considers_say: bool = True
"""
If True, only say statements will be assigned translation ids.
"""

safe_text: bool = False
"""
If True, invalid text is displayed. If False, it's ignored.
"""

live2d_old_beziers: bool = False
"""
If True, live2d will use the old Bezier curve behavior, which uses easing. If False, the Cardano interpretation
of beziers is used.
"""

live2d_pose: bool = True
"""
If True, Live2D displayables use the pose file of their model, unless the `pose` parameter says otherwise. If False,
pose files are ignored by default.
"""

live2d_physics: bool = True
"""
If True, Live2D displayables will use the physics file of their model, unless the `physics` parameter says
otherwise. If False, physics files are ignored by default.
"""

live2d_mask_clipping: bool = True
"""
If True, the textures Live2D uses for clipping masks are cropped to the bounds of the mask's geometry, which uses less
memory. If False, each mask texture covers the model's whole canvas.
"""

special_directory_map: dict[str, list[str]] = {"images": ["images"], "audio": ["audio"], "fonts": ["fonts"]}
"""
This maps the special directory names ('images', 'audio', 'fonts') to a list of directories that will
be searched for that kind of file.
"""

audio_directories: list[str] = ["audio"]
"""
A list of directories used to populate the audio namespace. These are also searched when loading an audio file by
name, after the directories in special_directory_map.
"""

image_directories: list[str] = ["images"]
"""
A list of directories used to define images automatically. These are also searched when loading an image file by
name, after the directories in special_directory_map.
"""

add_to_special_directories: bool = True
"""
If True, audio_directories and image_directories are searched when loading a file by name. If False, only the
directories in special_directory_map are searched.
"""

font_size_adjust: dict[str, float | Callable[[str, float], float]] = {}
"""
A map from font name to a multiplier or function that's used to adjust the size of a font.
"""

font_memory_buffer_size: int = 2 * 1024 * 1024
"""
Fonts smaller than this many bytes are loaded into memory by the harfbuzz shaper. Larger fonts are read from
disk as needed.
"""

scene_uses_tag_layer: bool = True
"""
If True, the scene statement will use the tag layer if a tag is known.
"""

renamed_files: dict[str, str] = {
    "dejavusans.ttf": "dejavusans.woff2",
    "dejavusans-bold.ttf": "dejavusans-bold.woff2",
    "twemojicolrv0.ttf": "twemojicolrv0.woff2",
    "_opendyslexic3-regular.ttf": "_opendyslexic3-regular.woff2",
}
"""
A map from file names to new file names. This is used to handle files that have been renamed. The keys must be
lower-case.
"""

windows_high_pixel_density: bool = bool(int(os.environ.get("RENPY_WINDOWS_HIGH_PIXEL_DENSITY", "1")))
"""
If true, Ren'Py will attempt to enable SDL3 high pixel densitiy on Windows. If false, it will not.
"""

after_init_callbacks: list[Callable[[], None]] = []
"""
A list of callbacks that are called at the very end of the init phase, before the game starts normal execution for the
first time. These are run just after defaults are set up, but only once, and before script statements are run.
"""

minimum_prediction_time_ns: int = 1000000
"""
The minimum amount of time Ren'Py will spend on predicting images even if there is a
frame to be drawn, in nanoseconds.
"""


del os
del collections


def init():
    global scene
    scene = renpy.exports.scene

    global show
    show = renpy.exports.show

    global hide
    hide = renpy.exports.hide

    global tts_function
    tts_function = renpy.display.tts.default_tts_function

    global notify
    notify = renpy.exports.display_notify

    global autoreload_functions
    autoreload_functions = [
        (r"\.(png|jpg|jpeg|webp|gif|tif|tiff|bmp|avif|svg)$", renpy.exports.flush_cache_file),
        (r"\.(mp2|mp3|ogg|opus|wav)$", renpy.audio.audio.autoreload),
    ]

    from renpy.uguu import GL_FUNC_ADD, GL_ONE, GL_ONE_MINUS_SRC_ALPHA, GL_ZERO, GL_DST_COLOR, GL_MIN, GL_MAX  # type: ignore

    gl_blend_func["normal"] = (GL_FUNC_ADD, GL_ONE, GL_ONE_MINUS_SRC_ALPHA, GL_FUNC_ADD, GL_ONE, GL_ONE_MINUS_SRC_ALPHA)
    gl_blend_func["add"] = (GL_FUNC_ADD, GL_ONE, GL_ONE, GL_FUNC_ADD, GL_ZERO, GL_ONE)
    gl_blend_func["multiply"] = (GL_FUNC_ADD, GL_DST_COLOR, GL_ONE_MINUS_SRC_ALPHA, GL_FUNC_ADD, GL_ZERO, GL_ONE)
    gl_blend_func["min"] = (GL_MIN, GL_ONE, GL_ONE, GL_MIN, GL_ONE, GL_ONE)
    gl_blend_func["max"] = (GL_MAX, GL_ONE, GL_ONE, GL_MAX, GL_ONE, GL_ONE)

    error_suggestion_handlers[AttributeError] = renpy.error.handle_attribute_error
    error_suggestion_handlers[NameError] = renpy.error.handle_name_error
    error_suggestion_handlers[ImportError] = renpy.error.handle_import_error
    error_suggestion_handlers[renpy.script.LabelNotFound] = renpy.script.LabelNotFound.get_suggestion
    error_suggestion_handlers[renpy.display.screen.ScreenNotFound] = renpy.display.screen.ScreenNotFound.get_suggestion
    error_suggestion_handlers[renpy.display.image.ImageNotFound] = renpy.display.image.ImageNotFound.get_suggestion

    locale_to_language_map.update(renpy.translation.locales)


def post_init():
    """
    Called after all init scripts have been run.
    """

    if renpy.config.raise_image_exceptions is None:
        renpy.config.raise_image_exceptions = renpy.config.developer

    if renpy.config.raise_image_load_exceptions is None:
        renpy.config.raise_image_load_exceptions = renpy.config.developer

    renpy.display.im.thread_local.raise_image_load_exceptions = bool(renpy.config.raise_image_load_exceptions)


def _get_suggestable_names() -> list[str]:
    """
    Returns the sorted names of the configuration variables that may be suggested when a game uses an unknown
    configuration variable. This includes variables created by common scripts or the game during init, and excludes
    private names, names in `_not_variables`, and undocumented variables in `_undocumented`.
    """

    return sorted(
        name
        for name in list(globals())
        if not name.startswith("_") and name not in _not_variables and name not in _undocumented
    )


_not_variables |= {"init", "post_init"}
