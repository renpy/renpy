#!/usr/bin/env python
from __future__ import print_function

import argparse
import os
import subprocess
import sys

import requests

from renpy import version_tuple  # @UnresolvedImport

branch = os.popen("git branch --show-current").read().strip()

SOURCE = [
    "/home/tom/ab/renpy",
    "/home/tom/ab/renpy-build-" + branch,
]


# Files in the dl directory that are not uploaded to the GitHub release.
GITHUB_EXCLUDE = {
    "android-native-symbols.zip",
    "public_key.pem",
    "public_key_mldsa.pem",
    "updates.ecdsa",
    "updates.mldsa",
}


from renpy.versions import generate_vc_version

from distribute import read_release_version


def get_release_notes(short_version):
    """
    Returns the notes for the GitHub release of `short_version` (a three-part version like 8.6.0).

    This is the contents of the release announcement at https://www.renpy.org/release/<short_version>.md if it
    exists, and otherwise a link to the release page. Errors other than a 404 are raised, so a network problem
    doesn't silently replace the announcement with the link.
    """

    url = "https://www.renpy.org/release/" + short_version + ".md"

    response = requests.get(url, timeout=30)

    if response.status_code != 404:
        response.raise_for_status()
        return response.content.decode("utf-8")

    print(f"{url} not found, using a link as the release notes.")
    return "See https://www.renpy.org/release/" + short_version


ap = argparse.ArgumentParser()

ap.add_argument("--release", action="store_true")
ap.add_argument("--prerelease", action="store_true")
ap.add_argument("--experimental", action="store_true")
ap.add_argument(
    "--no-tag", "-n", action="store_true", help="Skip creating tags. The current commit must already be tagged."
)
ap.add_argument("--push-tags", action="store_true")
ap.add_argument("--delete-tag")
ap.add_argument("--github", action="store_true")
ap.add_argument("--real", action="store_true")
ap.add_argument("--version")

args = ap.parse_args()

if args.no_tag and not subprocess.check_output(["git", "tag", "--points-at", "HEAD"]):
    ap.error("--no-tag requires the current commit to have a tag.")

if args.version:
    version = args.version
else:
    version = generate_vc_version()["version"]

short_version = version.partition("+")[0].rpartition(".")[0]
major = version.partition(".")[0]

print("Version", version)

if not args.real:
    print("Did you want to use scripts/add_all.sh? If not, give --real.")
    sys.exit(1)

if args.github:
    notes = get_release_notes(short_version)

    subprocess.check_call(["git", "push", "--tags"])
    subprocess.check_call([
        "gh",
        "release",
        "create",
        version,
        "--notes",
        notes,
        "-t",
        "Ren'Py {}".format(short_version),
    ])

    dn = "/home/tom/ab/renpy/dl/" + short_version

    for fn in os.listdir(dn):
        if os.path.isdir(os.path.join(dn, fn)):
            continue

        if fn == ".build_cache":
            continue

        if fn.endswith(".update.gz"):
            continue

        if fn.endswith(".update.json"):
            continue

        if fn.startswith("updates.json"):
            continue

        if fn.endswith(".zsync"):
            continue

        if fn.endswith(".sums"):
            continue

        if fn in GITHUB_EXCLUDE:
            continue

        subprocess.check_call(["gh", "release", "upload", version, os.path.join(dn, fn)])

    sys.exit(0)


# Don't publish a build of something other than the current version.
if args.release or args.prerelease or args.experimental:
    release_version = read_release_version("/home/tom/ab/renpy/dl/" + short_version)

    if release_version != version:
        print("dl/{} contains {}, not {}.".format(short_version, release_version, version))
        sys.exit(1)

if args.release:
    subprocess.check_call(["/home/tom/ab/renpy/scripts/checksums.py", "/home/tom/ab/renpy/dl/" + short_version])

if args.delete_tag:
    for i in SOURCE:
        os.chdir(i)

        if i == SOURCE[0]:
            tag = args.delete_tag
        else:
            tag = "renpy-" + args.delete_tag

        subprocess.call([
            "git",
            "tag",
            "-d",
            tag,
        ])

    sys.exit(0)

if args.push_tags:
    for i in SOURCE:
        os.chdir(i)

        if subprocess.call(["git", "push", "--tags"]):
            print("Tags not pushed: {}".format(os.getcwd()))
            sys.exit(1)

    print("Pushed tags.")
    sys.exit(0)

if args.release:
    links = ["release", "prerelease", "experimental"]
    tag = True
elif args.prerelease:
    links = ["prerelease", "experimental"]
    tag = True
elif args.experimental:
    links = ["experimental"]
    tag = False
else:
    links = []
    tag = False

if args.no_tag:
    tag = False

links = [i + "-" + major for i in links]

if tag:
    for i in SOURCE:
        os.chdir(i)

        if subprocess.call(["git", "diff", "--quiet", "HEAD"]):
            print("Directory not checked in: {}".format(os.getcwd()))
            sys.exit(1)

    for i in SOURCE:
        os.chdir(i)

        if i == SOURCE[0]:
            tag = version
        else:
            tag = "renpy-" + version

        subprocess.check_call(["git", "tag", "-a", tag, "-m", "Tagging Ren'Py + " + version + " release."])

os.chdir("/home/tom/ab/renpy/dl")

for i in links:
    if os.path.exists(i):
        os.unlink(i)
    os.symlink(short_version, i)

os.chdir("/home/tom/ab/website")
subprocess.check_call("./upload.sh")

os.chdir("/home/tom/ab/renpy/sphinx")
if args.release:
    subprocess.check_call("./upload.sh")
elif args.prerelease:
    subprocess.check_call("./upload_dev.sh")

print("Version", version)
