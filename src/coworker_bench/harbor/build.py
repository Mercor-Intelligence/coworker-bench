"""Build a Harbor image from this tree, or check that the tree still states what it ships.

    cb image contents --check   # docker/harbor-base.contents.txt vs a fresh staging
    cb image build --substrate coworker-bench-substrate:local --tag coworker-bench-base:local
    cb image build --target agent    # the agent's image: the agent loop only
    cb image build --target grader   # the verifier's image: the grader and the judge only

`--target` picks the image: `base` (the default; the world service builds on it), `agent` or `grader`.
Only the base needs the substrate (`docker build -f docker/substrate.Dockerfile .`, see README.md).
"""

from __future__ import annotations

import argparse
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]

from coworker_bench.harbor.images import (  # noqa: E402
    AGENT_CONTENTS_FILE,
    DEFAULT_AGENT_IMAGE,
    DEFAULT_GRADER_IMAGE,
    DEFAULT_SUBSTRATE,
    GRADER_CONTENTS_FILE,
    IMAGE_CONTENTS_FILE,
    build_base,
    context_manifest,
    push_image,
    stage_agent_context,
    stage_base_context,
    stage_grader_context,
)

TARGETS = ("base", "agent", "grader")
CONTENTS = {"base": IMAGE_CONTENTS_FILE, "agent": AGENT_CONTENTS_FILE, "grader": GRADER_CONTENTS_FILE}
DEFAULT_TAG = {"base": "coworker-bench-base:local", "agent": DEFAULT_AGENT_IMAGE, "grader": DEFAULT_GRADER_IMAGE}


def stage(target: str, ctx: Path) -> Path:
    """Stage a target's build context (looked up by name so a test can replace a stager)."""
    stager = {"base": stage_base_context, "agent": stage_agent_context, "grader": stage_grader_context}[target]
    return stager(REPO, ctx)


def cmd_contents(args: argparse.Namespace) -> int:
    target = args.target
    listing = CONTENTS[target]
    with tempfile.TemporaryDirectory(prefix="coworker-bench-contents-") as tmp:
        rows = context_manifest(stage(target, Path(tmp) / "ctx"))
    text = "\n".join(rows) + "\n"
    current = listing.read_text() if listing.is_file() else ""
    if text == current:
        print(f"{listing.name} is current ({len(rows)} files)")
        return 0
    if args.check:
        print(f"{listing.name} is stale; run `contents` without --check and review the diff")
        return 1
    listing.write_text(text)
    print(f"wrote {listing} ({len(rows)} files)")
    return 0


def cmd_image(args: argparse.Namespace) -> int:
    tag = args.tag or DEFAULT_TAG[args.target]
    with tempfile.TemporaryDirectory(prefix="coworker-bench-base-") as tmp:
        ctx = stage(args.target, Path(tmp) / "ctx")
        # Only the base builds on the substrate; only the grader's image installs Claude Code.
        substrate = args.substrate if args.target == "base" else None
        rc = build_base(ctx, tag, substrate=substrate, platform=args.platform, judge=args.target == "grader")
    if rc == 0 and args.push:
        rc = push_image(tag)
    return rc


def add_contents_options(parser: argparse.ArgumentParser) -> None:
    """The `contents` verb's options, shared with the cb command line."""
    parser.add_argument("--target", choices=TARGETS, default="base", help="which image's list (default base)")
    parser.add_argument("--check", action="store_true", help="fail if the list is out of date")
    parser.set_defaults(func=cmd_contents)


def add_image_options(parser: argparse.ArgumentParser) -> None:
    """The `image` verb's options, shared with the cb command line."""
    parser.add_argument(
        "--target",
        choices=TARGETS,
        default="base",
        help="the image to build: base, agent for the agent's own, or grader for the verifier's own (default base)",
    )
    parser.add_argument(
        "--substrate",
        default=DEFAULT_SUBSTRATE,
        help=f"the substrate image the base builds on (default {DEFAULT_SUBSTRATE}); "
        "the agent and grader images do not use one",
    )
    parser.add_argument(
        "--tag",
        default=None,
        help="the tag to give the image (default coworker-bench-base:local, "
        f"{DEFAULT_AGENT_IMAGE} for --target agent, {DEFAULT_GRADER_IMAGE} for --target grader)",
    )
    parser.add_argument("--platform", default=None, help="linux/amd64 or linux/arm64")
    parser.add_argument("--push", action="store_true", help="push the image after it builds")
    parser.set_defaults(func=cmd_image)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="verb", required=True)
    add_contents_options(sub.add_parser("contents", help="regenerate or check an image's file list"))
    add_image_options(sub.add_parser("image", help="stage the context and docker build a Harbor image"))
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
