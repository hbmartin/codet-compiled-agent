#!/usr/bin/env python3
"""Explicit, offline import of captured Codex messages. Not needed to build or run Codet."""
import argparse
import hashlib
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL_SLUG = r"[a-zA-Z0-9._-]+"
CAPTURE_SOURCE = re.compile(rf"model-captures/({MODEL_SLUG})\.json")
MODE_NAMES = ("default", "plan")
APPROVAL_POLICIES = ("on_request", "never")
GPT_62_SOL_DEFAULT = "fe48388213363ce4658ab312cf36b2d32bac04b4fb285124dc694553910751d0"


def write_utf8(path, text):
    with tempfile.TemporaryDirectory(prefix=".import-", dir=path.parent) as directory:
        staged = Path(directory) / path.name
        with staged.open("w", encoding="utf-8", newline="\n") as output:
            output.write(text)
        staged.replace(path)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def json_text(value):
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def adapt(text, family):
    edits = []

    def replace(before, after, reason):
        nonlocal text
        if before != after and before in text:
            count = text.count(before)
            text = text.replace(before, after)
            edits.append(dict(reason=reason, before=before, after=after, count=count))

    if family == "instructions":
        opening = text.splitlines()[0] if text else ""
        if opening.startswith("You are Codex,"):
            replace(opening, "You are Codet, a terminal coding assistant. You and the user share "
                    "one workspace, and your job is to collaborate with them until their intended "
                    "goal is completely handled.", "Codet identity without a model-family claim")
        replace("As Codex,", "As Codet,", "Codet identity")
        replace("as Codex:", "as Codet:", "Codet identity")
        plugins = re.search(r"^# Plugins and Apps\n.*?(?=^# [^\n]+|\Z)", text, re.M | re.S)
        if plugins:
            replace(plugins.group(), "", "Unavailable connector and plugin workflows")
        for heading in ("# Apps (Connectors)", "# Plugins", "### Visualizations"):
            pattern = re.escape(heading) + r"\n.*?(?=\n#{1," + str(len(heading.split()[0])) + r"} |\Z)"
            for match in list(re.finditer(pattern, text, re.S)):
                replace(match.group(), "", "Unavailable connector/plugin/inline visualization workflow")
        # Adapt complete known sentences/clauses rather than discarding mixed lines.
        replace("Batch independent searches and reads in one functions.exec using await Promise.allSettled([...]); inspect every result.",
                "Batch related searches and reads when practical; execute direct tools sequentially and inspect every result.",
                "Sequential direct inspection tools")
        replace("When calling `functions.exec`, parallelize independent tool calls by awaiting Promises. Dependent operations, approvals, mutations, or operations that may not parallelize cleanly, can be sequential.",
                "Group independent read-only work when practical. Keep dependent operations, approvals and mutations ordered; Codet executes direct tool calls sequentially.",
                "No JavaScript orchestration")
        replace("When possible, prefer parallelization over sequential tool calls, as this will help with round-trip latency and let you get work done faster.",
                "Group related reads when practical; direct tool calls execute sequentially.",
                "Sequential tool execution")
        replace("You parallelize tool calls whenever you can, especially file reads such as `cat`, `rg`, `sed`, `ls`, `git show`, `nl`, and `wc`. You use `multi_tool_use.parallel` for that parallelism, and only that.",
                "Group related file inspections such as `cat`, `rg`, `sed`, `ls`, `git show`, `nl`, and `wc` in direct tool calls; those calls execute sequentially.",
                "No parallel-tool wrapper; preserve shell-output guidance")
        replace("Playwright screenshots and canvas-pixel checks", "available browser screenshots and visual checks", "Tiger browser verification")
        replace("image search, known relevant images, or generated bitmap images", "available relevant local or user-supplied images", "No hosted image-search/generation tool")
        replace('Open and read the skill according to its location: filesystem skills should be read from the filesystem, environment-owned skills should be access via the corresponding environment, and orchestrator skills should be discovered by calling `skills.list` with `{"authority":{"kind":"orchestrator"}}`, selecting the matching package, and passing its `main_resource` to `skills.read`.',
                "Open and read listed filesystem SKILL.md files through exec_command, or read_file in Plan mode. Non-filesystem skill providers are unavailable; do not invent local paths for them.",
                "Filesystem-only skills; retain reread guidance")
        for instruction in re.findall(r"^Open and read the skill according to its location: .*?`skills\.read`\.", text, re.M):
            replace(instruction, "Open and read listed filesystem SKILL.md files through exec_command, or read_file in Plan mode. "
                    "Non-filesystem skill providers are unavailable; do not invent local paths for them.",
                    "Filesystem-only skills; retain reread guidance")
        replace('For a filesystem path, open the file. For an environment-owned file, use the filesystem of the owning environment. For an orchestrator reference, call `skills.list` with `{"authority":{"kind":"orchestrator"}}`, select the matching package, and pass its `main_resource` to `skills.read`. For another non-filesystem reference, use its indicated tool or provider.',
                "For a filesystem path, read it through exec_command, or read_file in Plan mode. Non-filesystem skill providers are unavailable; do not invent local paths for them.",
                "Filesystem skills; preserve alias expansion and reading through EOF")
        replace(" For orchestrator skills, pass the exact referenced resource identifier with the same authority and package to `skills.read`; do not treat `skill://` identifiers as filesystem paths.",
                " Non-filesystem references cannot be read by Codet; do not treat skill:// identifiers as filesystem paths.",
                "Preserve relative supporting-resource resolution")
        replace(" For orchestrator skills, use `skills.read` and the available tools; do not invent a local path.",
                " Non-filesystem skill readers are unavailable; do not invent a local path.",
                "Retain preference for provided scripts")
        replace("`functions.request_user_input_async`", "`request_user_input_async`", "Direct tool name")
        replace("For user-facing questions, you can use the `functions.send_message_to_user_async` or "
                "`request_user_input_async` tool, depending on which is available.",
                "Use `request_user_input_async` for questions during ongoing work when it is listed. "
                "Use `send_message_to_user_async` when it is listed and a message needs the user's attention.",
                "Distinguish asynchronous questions from status messages")
        replace("`functions.send_user_message_async` or `request_user_input_async` tool (depending on which is available)",
                "`request_user_input_async` tool when available", "Direct asynchronous question tool")
        # Remove only guardian-specific clauses; retain ordinary permission explanations.
        replace(", or approval auto-review block", "", "No automatic approval reviewer")
        for sentence in list(re.findall(r"If you receive an auto-review rejection[^\n]*?summarize the stated reason\.", text)):
            replace(sentence, "When an application permission rule denies an action, explain the action and reason, continue unrelated authorized work, and do not retry or use another tool to bypass the denial.",
                    "Application authorization replaces guardian rejection")
        replace("Put this explanation in a short, separate paragraph at the end of both commentary and final, after any permission question.",
                "Put this explanation in a short, separate paragraph after any permission question.", "Terminal permission explanation")
        replace("You have two channels for staying in conversation with the user:",
                "You communicate through streamed assistant text and a final answer:", "Terminal communication surface")
        for old in ("Do NOT put a final response in the commentary channel that should be asked in the final channel.",
                    "Do NOT put a final response (e.g. a blocking / clarifying question) in the commentary channel that should be asked in the final channel."):
            replace(old, "Use progress updates for ongoing work and put the final response in a self-contained final answer.", "Complete terminal communication sentence")
        for before, after in (("in the `commentary` channel", "through progress updates"),
                              ("in `commentary` channel", "through progress updates"),
                              ("to the `commentary` channel", "as progress updates"),
                              ("use the `commentary` channel", "provide progress updates"),
                              ("in the commentary channel", "through progress updates"),
                              ("to the `final` channel", "as your final answer"),
                              ("in the final channel", "in the final answer"),
                              ("in the commentary channel", "through progress updates"),
                              (", since they are collapsed after the final answer is shown to users", ""),
                              ("but you will see all prior user requests", "but earlier user requests may be represented in the summary"),
                              ("but you will still see all prior user requests", "but earlier user requests may be represented in the summary")):
            replace(before, after, "Terminal communication and compaction capabilities")
    if family == "mode":
        if digest(text) == GPT_62_SOL_DEFAULT:
            replace("## request_user_input availability", "## Asynchronous questions",
                    "Default mode question heading")
            replace("Use the `request_user_input` tool only", "Use the `request_user_input_async` tool only",
                    "Default mode offers asynchronous questions")
            replace("If `request_user_input` returns no answers, continue with best judgment instead "
                    "of asking again or treating the turn as blocked.",
                    "If an optional answer does not arrive, continue with best judgment. "
                    "Wait for required answers before dependent work.",
                    "Asynchronous replies arrive separately")
            replace("Never use the `request_user_input` tool for permission requests",
                    "Never use the `request_user_input_async` tool for permission requests",
                    "Retain the application approval boundary")
        for line in list(text.splitlines()):
            if "active mode changes only" in line:
                replace(line, "The mode is selected by Codet's permission_mode setting. Only a "
                        "runtime mode change changes it; user requests do not.", "Codet mode selection")
        replace("You are in **Plan Mode** until a developer message explicitly ends it.",
                "You are in **Plan Mode** while Codet's permission_mode is plan.", "Codet mode selection")
        replace("Plan Mode is not changed by user intent, tone, or imperative language.",
                "Plan Mode is not changed by user intent, tone, or imperative language.", "Mode semantics")
        replace("* Tests, builds, or checks that may write to caches or build artifacts (for example, `target/`, `.cache/`, or snapshots) so long as they do not edit repo-tracked files",
                "* Inspect existing test/build results through read_file. Shell execution, including tests and builds, is unavailable in Codet Plan mode.",
                "Codet Plan mode denies all shell execution")
        replace("* Static analysis, inspection, and repo exploration", "* Inspection and repo exploration through read_file and available observation tools", "No shell in Plan mode")
        replace("* Dry-run style commands when they do not edit repo-tracked files", "* Available desktop observation tools that do not change application state", "No shell in Plan mode")
        replace("for example: search relevant files, inspect likely entrypoints/configs, confirm current implementation shape",
                "for example: inspect relevant directories, entrypoints and configs with read_file", "Plan inspection tool")
        replace("for example: `search relevant files`", "for example: inspect files with read_file", "Plan inspection tool")
    if family == "approval" and text:
        replace(text, "Tool authorization is enforced by Codet's application rules, not an OS sandbox. "
                "An allow rule or application approval is required for all shell execution and other mutations unless the selected "
                "permission mode grants them. Explicit deny rules prevail. Do not request shell "
                "escalation or use another tool to bypass a denial.\n", "Tiger application authorization replaces sandbox escalation")
    for line in list(text.splitlines()):
        if line.startswith("Open and read listed filesystem SKILL.md") and line != line.rstrip():
            replace(line, line.rstrip(), "Normalize adapted skill paragraph whitespace")
    return text, edits


def model_slug(model):
    slug = model.get("slug") if isinstance(model, dict) else None
    if not isinstance(slug, str) or not re.fullmatch(MODEL_SLUG, slug):
        raise ValueError("Invalid model slug")
    return slug


def capture_prompt_fields(section, names):
    if section is None:
        return dict.fromkeys(names)
    if not isinstance(section, dict):
        raise ValueError("Expected an object for prompt fields")
    values = {name: section.get(name) for name in names}
    for name, value in values.items():
        if value is not None:
            if not isinstance(value, str):
                raise ValueError(f"Expected a string or null for {name}")
            value.encode("utf-8")
    return values


def capture_model(data, path):
    try:
        models = json.loads(data)["models"]
        if not isinstance(models, list) or len(models) != 1:
            raise ValueError("Expected exactly one model")
        model = models[0]
        slug = model_slug(model)
        default = model.get("default_reasoning_level")
        levels = model.get("supported_reasoning_levels", [])
        if not isinstance(levels, list):
            raise ValueError("Expected a list of reasoning efforts")
        efforts = [level["effort"] for level in levels]
        if any(not isinstance(effort, str) or not effort for effort in efforts):
            raise ValueError("Expected non-empty reasoning effort strings")
        if default is not None and (not isinstance(default, str) or (default and default not in efforts)):
            raise ValueError("Default reasoning effort must be one of the supported efforts")
        for effort in efforts:
            effort.encode("utf-8")
        messages = model.get("model_messages")
        if messages is None:
            messages = {}
        return dict(slug=slug, default_reasoning_level=default,
                    supported_reasoning_levels=[dict(effort=effort) for effort in efforts],
                    model_messages={
                        **capture_prompt_fields(messages, ("instructions_template",)),
                        "collaboration_modes": capture_prompt_fields(messages.get("collaboration_modes"), MODE_NAMES),
                        "approvals": capture_prompt_fields(messages.get("approvals"), APPROVAL_POLICIES),
                    })
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"Invalid model capture {path}: {error}") from error


def saved_captures(destination, primary_slugs):
    captures = {}
    for path in sorted((destination / "model-captures").glob("*.json")):
        source = path.relative_to(destination).as_posix()
        data = path.read_bytes()
        model = capture_model(data, path)
        slug = model["slug"]
        if path.stem != slug:
            raise ValueError(f"Invalid model capture {path}: filename must match slug {slug}")
        captures[source] = (hashlib.sha256(data).hexdigest(), [] if slug in primary_slugs else [model])
    return captures


def managed_prompt_files(directory):
    return (path for path in directory.glob("*.md") if re.fullmatch(r"[0-9a-f]{64}", path.stem))


def read_previous_manifest(manifest_path, rebuild_manifest):
    contents = None
    try:
        contents = manifest_path.read_bytes()
        previous = json.loads(contents)
    except FileNotFoundError:
        if not any(any(managed_prompt_files(manifest_path.parent / name)) for name in ("assets", "upstream")):
            return None, {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        pass
    else:
        sources = previous.get("sources") if isinstance(previous, dict) else None
        if isinstance(sources, dict) and sources:
            return contents, sources
    if not rebuild_manifest:
        raise ValueError(
            f"Cannot verify existing capture sources from {manifest_path}. "
            "Restore a usable manifest or rerun with --rebuild-manifest to rebuild from available inputs "
            "and preserve orphaned prompt files."
        )
    return contents, {}


def check_missing_captures(manifest_path, sources, captures, retire_captures):
    retired = set()
    for slug in retire_captures:
        if not re.fullmatch(MODEL_SLUG, slug):
            raise ValueError(f"Invalid capture slug {slug!r}")
        source = f"model-captures/{slug}.json"
        if source in captures:
            raise ValueError(f"Remove {manifest_path.parent / source} before using --retire-capture {slug}")
        retired.add(source)

    missing_slugs = []
    for source in sorted(sources.keys() - captures.keys()):
        match = CAPTURE_SOURCE.fullmatch(source)
        if match:
            if source not in retired:
                raise ValueError(
                    f"Missing model capture {manifest_path.parent / source}. "
                    f"Restore the file or rerun with --retire-capture {match[1]}."
                )
            missing_slugs.append(match[1])
    return missing_slugs


def save_recovery_backup(destination, previous_manifest, orphans, retired_slugs):
    if previous_manifest is None and not orphans:
        return

    recovery_dir = destination / ".recovery"
    recovery_dir.mkdir(parents=True, exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix="rebuild-", dir=recovery_dir))
    saved = []
    try:
        if previous_manifest is not None:
            (backup / "manifest.json").write_bytes(previous_manifest)
            saved.append(Path("manifest.json"))
        for path in orphans:
            relative = path.relative_to(destination)
            target = backup / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
            saved.append(relative)
    except OSError:
        shutil.rmtree(backup, ignore_errors=True)
        raise

    print(f"Saved prompt recovery backup in {backup}", file=sys.stderr)
    for path in saved:
        print(f"  {path}", file=sys.stderr)
    if retired_slugs:
        print(f"Acknowledged capture retirement for {', '.join(retired_slugs)}", file=sys.stderr)


def import_bundle(catalog, supporting, modes, destination, *, append_model=False, retire_captures=(),
                  rebuild_manifest=False):
    catalog_bytes = catalog.read_bytes()
    manifest_path = destination / "manifest.json"
    files = {}
    if append_model:
        if rebuild_manifest:
            raise ValueError("--rebuild-manifest requires a full import")
        if retire_captures:
            raise ValueError("--retire-capture requires a full import")
        model = capture_model(catalog_bytes, catalog)
        slug = model["slug"]
        if not manifest_path.is_file():
            raise ValueError(f"Append requires an existing manifest at {manifest_path}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if slug in manifest["models"] or slug in manifest["catalog"]:
            raise ValueError("Model is already bundled: " + slug)
        source = f"model-captures/{slug}.json"
        capture = json_text({"models": [model]})
        catalogs = {source: (digest(capture), [model])}
        files[destination / source] = capture
    else:
        models = json.loads(catalog_bytes)["models"]
        primary_slugs = {model_slug(model) for model in models}
        captures = saved_captures(destination, primary_slugs)
        previous_manifest, sources = read_previous_manifest(manifest_path, rebuild_manifest)
        retired_slugs = check_missing_captures(manifest_path, sources, captures, retire_captures)
        catalogs = {"models-manager/models.json": (hashlib.sha256(catalog_bytes).hexdigest(), models),
                    **captures}
        manifest = dict(version=1, sources={}, assets={}, models={}, bundled={}, catalog={})

    def asset(text, family, source):
        if text is None:
            return None
        original = digest(text)
        adapted, edits = adapt(text, family)
        key = digest(adapted)
        for sub, name, content in (("upstream", original, text), ("assets", key, adapted)):
            files[destination / sub / (name + ".md")] = content
        entry = manifest["assets"].setdefault(key, dict(adapted_sha256=key, origins=[]))
        origin = next((o for o in entry["origins"] if o["upstream_sha256"] == original), None)
        if origin is None:
            origin = dict(upstream_sha256=original, edits=edits, sources=[])
            entry["origins"].append(origin)
        origin["sources"].append(source)
        return key

    def add_model(model, source):
        slug = model["slug"]
        messages = model.get("model_messages") or {}
        collaboration = messages.get("collaboration_modes") or {}
        approvals = messages.get("approvals") or {}
        manifest["catalog"][slug] = {
            "default_effort": model.get("default_reasoning_level") or "",
            "efforts": [entry["effort"] for entry in model.get("supported_reasoning_levels", [])]}
        manifest["models"][slug] = {
            "instructions": asset(messages.get("instructions_template"), "instructions", source + "/instructions_template"),
            **{mode: asset(collaboration.get(mode), "mode", f"{source}/collaboration_modes/{mode}") for mode in MODE_NAMES},
            **{f"approval_{policy}": asset(approvals.get(policy), "approval", f"{source}/approvals/{policy}")
               for policy in APPROVAL_POLICIES}}

    for source, (source_hash, models) in catalogs.items():
        manifest["sources"][source] = source_hash
        for index, model in enumerate(models):
            add_model(model, f"{source}#/models/{index}/model_messages")

    if not append_model:
        supporting_files = {
            "compact": (supporting, "templates/compact/prompt.md", "compact"),
            "summary_prefix": (supporting, "templates/compact/summary_prefix.md", "summary_prefix"),
            **{mode: (modes, f"templates/{mode}.md", "mode") for mode in MODE_NAMES},
            **{f"approval_{policy}": (supporting, f"templates/permissions/approval_policy/{policy}.md", "approval")
               for policy in APPROVAL_POLICIES},
        }
        for name, (root, relative, family) in supporting_files.items():
            path = root / relative
            source = ("collaboration-mode-templates/" if family == "mode" else "prompts/") + relative
            manifest["sources"][source] = hashlib.sha256(path.read_bytes()).hexdigest()
            manifest["bundled"][name] = asset(path.read_text(encoding="utf-8"), family, source)

    files[manifest_path] = json_text(manifest)
    if not append_model:
        orphans = sorted(path for directory in ("assets", "upstream")
                         for path in managed_prompt_files(destination / directory) if path not in files)
        if rebuild_manifest:
            save_recovery_backup(destination, previous_manifest, orphans, retired_slugs)
    for path, content in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        write_utf8(path, content)
    if append_model or rebuild_manifest:
        return
    for path in orphans:
        path.unlink()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--supporting", type=Path)
    parser.add_argument("--modes", type=Path)
    parser.add_argument("--append-model", action="store_true")
    parser.add_argument("--retire-capture", metavar="SLUG", action="append", default=[],
                        help="Acknowledge an intentionally removed model capture during a full import. Repeat for each slug.")
    parser.add_argument("--rebuild-manifest", action="store_true",
                        help="Recover an existing bundle and back up its prior manifest and orphaned prompt files.")
    parser.add_argument("--output", type=Path, default=ROOT / "prompts")
    args = parser.parse_args()
    if not args.append_model and (args.supporting is None or args.modes is None):
        parser.error("--supporting and --modes are required for a full import")
    try:
        import_bundle(args.catalog, args.supporting, args.modes, args.output,
                      append_model=args.append_model, retire_captures=args.retire_capture,
                      rebuild_manifest=args.rebuild_manifest)
    except ValueError as error:
        parser.error(str(error))
