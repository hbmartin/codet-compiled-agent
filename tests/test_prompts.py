"""Offline source integrity, exact adaptation replay and sparse-catalog regression checks."""
import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("import_prompts", ROOT / "scripts/import-prompts.py")
importer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(importer)


def import_inputs(root, models):
    catalog = root / "models.json"
    catalog.write_text(json.dumps({"models": models}, ensure_ascii=False), encoding="utf-8")
    supporting = root / "supporting"
    modes = root / "modes"
    for path in (supporting / "templates/compact/prompt.md", supporting / "templates/compact/summary_prefix.md",
                 supporting / "templates/permissions/approval_policy/on_request.md",
                 supporting / "templates/permissions/approval_policy/never.md",
                 modes / "templates/default.md", modes / "templates/plan.md"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(path.name + " 雪 ’ — …\n", encoding="utf-8")
    return catalog, supporting, modes


class PromptBundle(unittest.TestCase):
    def test_cmake_embeds_literal_bytes_and_keeps_unchanged_header(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            text = "Literal @VAR@ ${interpolation}\n#cmakedefine ENABLED\n雪🌲\n"
            key = hashlib.sha256(text.encode("utf-8")).hexdigest()
            (root / "prompts/assets").mkdir(parents=True)
            (root / "prompts/assets" / (key + ".md")).write_bytes(text.encode("utf-8"))
            manifest = {"assets": {key: {}}, "models": {"gpt-5.5": {name: key for name in
                        ("instructions", "default", "plan", "approval_on_request", "approval_never")}},
                        "bundled": {name: key for name in
                        ("compact", "summary_prefix", "default", "plan", "approval_on_request", "approval_never")}}
            (root / "prompts/manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            (root / "CMakeLists.txt").write_text('cmake_minimum_required(VERSION 3.20)\nproject(fixture NONE)\nset(VAR changed)\nset(ENABLED 1)\ninclude("' + str(ROOT / "cmake/prompts.cmake") + '")\n', encoding="utf-8")
            command = ["cmake", "-S", str(root), "-B", str(root / "build")]
            subprocess.run(command, check=True, capture_output=True)
            header = root / "build/generated/prompts.hpp"
            self.assertIn(text.encode("utf-8"), header.read_bytes())
            timestamp = header.stat().st_mtime_ns
            subprocess.run(command, check=True, capture_output=True)
            self.assertEqual(header.stat().st_mtime_ns, timestamp)

    def test_adaptation_preserves_distinct_skill_steps_and_permission_explanations(self):
        originals = [(p, p.read_text(encoding="utf-8")) for p in (ROOT / "prompts/upstream").glob("*.md")]
        for path, original in originals:
            if not original.startswith("You are Codex,"):
                continue
            adapted, _ = importer.adapt(original, "instructions")
            with self.subTest(asset=path.name):
                for unavailable in ("functions.exec", "multi_tool_use.parallel", "skills.list", "skills.read",
                                    "auto-review rejection", "to the final answer", "the progress updates"):
                    self.assertNotIn(unavailable, adapted)
                if "If a read is truncated or paginated, continue until EOF." in original:
                    self.assertIn("If a read is truncated or paginated, continue until EOF.", adapted)
                    self.assertIn("expand the matching root alias", adapted)
                    self.assertIn("prefer running or patching provided scripts", adapted)
                if "Avoid re-reading skills when possible." in original:
                    self.assertIn("Avoid re-reading skills when possible.", adapted)
                if "approval auto-review block" in original:
                    self.assertIn("explicitly explain why you need the confirmation", adapted)
                    self.assertIn("SKILL.md, AGENTS.md, memory", adapted)
                if "The final answer must always be fully self-contained" in original:
                    self.assertIn("The final answer must always be fully self-contained", adapted)

    def test_identity_adaptation_preserves_product_references(self):
        original = ("You are Codex, fixture.\nAs Codex, help the user.\n"
                    "You have a vivid inner life as Codex: curious and present.\n"
                    "Use the Codex source snapshot as a reference.\n")
        adapted, edits = importer.adapt(original, "instructions")
        self.assertTrue(adapted.startswith("You are Codet,"))
        self.assertIn("As Codet, help the user.", adapted)
        self.assertIn("You have a vivid inner life as Codet: curious and present.", adapted)
        self.assertIn("Use the Codex source snapshot as a reference.", adapted)
        replayed = original
        for edit in edits:
            self.assertEqual(replayed.count(edit["before"]), edit["count"])
            replayed = replayed.replace(edit["before"], edit["after"])
        self.assertEqual(replayed, adapted)

    def test_older_default_templates_readapt_to_the_bundled_bytes(self):
        bundle = ROOT / "prompts"
        manifest = json.loads((bundle / "manifest.json").read_bytes())
        for key in (manifest["bundled"]["default"], manifest["models"]["gpt-6.1-sol"]["default"]):
            committed = (bundle / "assets" / (key + ".md")).read_bytes()
            for origin in manifest["assets"][key]["origins"]:
                upstream = bundle / "upstream" / (origin["upstream_sha256"] + ".md")
                adapted, _ = importer.adapt(upstream.read_text(encoding="utf-8"), "mode")
                with self.subTest(upstream=upstream.name):
                    self.assertEqual(adapted.encode("utf-8"), committed)
                    self.assertIn("for permission requests", adapted)

    def test_offline_catalog_records_only_selection_metadata(self):
        manifest = json.loads((ROOT / "prompts/manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(set(manifest["catalog"]), set(manifest["models"]))
        for model in manifest["catalog"].values():
            self.assertEqual(set(model), {"default_effort", "efforts"})
            if model["default_effort"]:
                self.assertIn(model["default_effort"], model["efforts"])

    def test_utf8_bytes_and_newlines_are_deterministic(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "unicode.md"
            text = "雪🌲é ’ — …\n"
            importer.write_utf8(target, text)
            self.assertEqual(target.read_bytes(), text.encode("utf-8"))
            self.assertEqual(importer.digest(text), hashlib.sha256(target.read_bytes()).hexdigest())

    def test_every_asset_has_complete_replayable_provenance(self):
        bundle = ROOT / "prompts"
        manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
        for key, asset in manifest["assets"].items():
            path = bundle / "assets" / (key + ".md")
            adapted = path.read_text(encoding="utf-8")
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), key)
            self.assertEqual(importer.digest(adapted), key)
            self.assertEqual(asset["adapted_sha256"], key)
            self.assertTrue(asset["origins"])
            for origin in asset["origins"]:
                path = bundle / "upstream" / (origin["upstream_sha256"] + ".md")
                text = path.read_text(encoding="utf-8")
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), origin["upstream_sha256"])
                self.assertEqual(importer.digest(text), origin["upstream_sha256"])
                for edit in origin["edits"]:
                    self.assertEqual(text.count(edit["before"]), edit["count"])
                    self.assertTrue(edit["reason"])
                    text = text.replace(edit["before"], edit["after"])
                self.assertEqual(text, adapted)
                self.assertTrue(origin["sources"])
        refs = [v for m in manifest["models"].values() for v in m.values()]
        refs += list(manifest["bundled"].values())
        self.assertTrue(all(r is None or r in manifest["assets"] for r in refs))
        self.assertLess(len(manifest["assets"]), len([r for r in refs if r]))
        for key in ("compact", "summary_prefix"):
            asset = manifest["assets"][manifest["bundled"][key]]
            self.assertTrue(all(not o["edits"] for o in asset["origins"]))

    def test_manifest_capture_sources_exist_and_match_hashes(self):
        bundle = ROOT / "prompts"
        manifest = json.loads((bundle / "manifest.json").read_bytes())
        for source, source_hash in manifest["sources"].items():
            if source.startswith("model-captures/"):
                with self.subTest(source=source):
                    path = bundle / source
                    self.assertTrue(path.is_file(), f"Missing capture {source}")
                    self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), source_hash)

    def test_bundled_gpt_62_capture_matches_its_catalog_and_adapted_assets(self):
        bundle = ROOT / "prompts"
        manifest = json.loads((bundle / "manifest.json").read_bytes())
        slug = "gpt-6.2-sol"
        source = f"model-captures/{slug}.json"
        self.assertIn(source, manifest["sources"])
        model, = json.loads((bundle / source).read_bytes())["models"]
        self.assertEqual(model["slug"], slug)
        self.assertEqual(manifest["catalog"][slug], {
            "default_effort": model["default_reasoning_level"],
            "efforts": [level["effort"] for level in model["supported_reasoning_levels"]],
        })
        messages = model["model_messages"]
        for field, family, raw, pointer in (
            ("instructions", "instructions", messages["instructions_template"], "instructions_template"),
            ("default", "mode", messages["collaboration_modes"]["default"], "collaboration_modes/default"),
        ):
            with self.subTest(field=field):
                adapted, _ = importer.adapt(raw, family)
                key = manifest["models"][slug][field]
                self.assertEqual(importer.digest(adapted), key)
                origin = next(o for o in manifest["assets"][key]["origins"] if o["upstream_sha256"] == importer.digest(raw))
                self.assertIn(f"{source}#/models/0/model_messages/{pointer}", origin["sources"])

    def test_import_preserves_null_empty_and_records_full_source_hash(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog, supporting, modes = import_inputs(root, [
                {"slug": "gpt-5.5", "model_messages": {"instructions_template": "You are Codex, 雪 ’ — …."}},
                {"slug": "missing"},
                {"slug": "empty", "model_messages": {"instructions_template": "", "collaboration_modes": {"plan": ""}}},
            ])
            output = root / "output"
            importer.import_bundle(catalog, supporting, modes, output)
            manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
            self.assertIsNone(manifest["models"]["missing"]["instructions"])
            self.assertEqual(manifest["models"]["empty"]["instructions"], importer.digest(""))
            self.assertEqual(manifest["models"]["empty"]["plan"], importer.digest(""))
            self.assertEqual(manifest["sources"]["models-manager/models.json"], hashlib.sha256(catalog.read_bytes()).hexdigest())
            before = {str(p.relative_to(output)): p.read_bytes() for p in output.rglob("*") if p.is_file()}
            importer.import_bundle(catalog, supporting, modes, output)
            self.assertEqual(before, {str(p.relative_to(output)): p.read_bytes() for p in output.rglob("*") if p.is_file()})
            additional = root / "addition.json"
            captured = {
                "slug": "added",
                "default_reasoning_level": "low",
                "supported_reasoning_levels": [{"effort": "low", "description": "Not a selection field"}],
                "model_messages": {"instructions_template": "You are Codex, fixture.\nAdded instructions.\n",
                                   "collaboration_modes": {"default": "", "unused": "Discard this"}},
                "unused": "Discard this too",
            }
            additional.write_text(json.dumps({"models": [captured]}), encoding="utf-8")
            importer.import_bundle(additional, None, None, output, append_model=True)
            updated = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(updated["bundled"], manifest["bundled"])
            self.assertEqual({key: updated["models"][key] for key in manifest["models"]},
                             manifest["models"])
            self.assertEqual(updated["catalog"]["added"], {"default_effort": "low", "efforts": ["low"]})
            saved_source = "model-captures/added.json"
            saved = output / saved_source
            saved_data = saved.read_bytes()
            saved_hash = hashlib.sha256(saved_data).hexdigest()
            self.assertEqual(updated["sources"][saved_source], saved_hash)
            self.assertNotIn(b"unused", saved_data)
            self.assertNotIn(b"description", saved_data)
            self.assertEqual(updated["models"]["added"]["default"], importer.digest(""))
            self.assertIsNone(updated["models"]["added"]["plan"])
            with self.assertRaisesRegex(ValueError, "already bundled"):
                importer.import_bundle(additional, None, None, output, append_model=True)

            def refresh(*, retire_captures=()):
                importer.import_bundle(catalog, supporting, modes, output, retire_captures=retire_captures)
                return json.loads((output / "manifest.json").read_bytes())

            def output_files():
                return {p.relative_to(output): p.read_bytes() for p in output.rglob("*") if p.is_file()}

            refreshed = refresh()
            self.assertEqual(refreshed["catalog"]["added"], updated["catalog"]["added"])
            self.assertEqual(refreshed["models"]["added"], updated["models"]["added"])
            self.assertEqual(refreshed["sources"][saved_source], saved_hash)
            instructions = refreshed["models"]["added"]["instructions"]
            upstream = importer.digest(captured["model_messages"]["instructions_template"])
            for directory, key in (("upstream", upstream), ("assets", instructions)):
                self.assertTrue((output / directory / (key + ".md")).is_file())
            expected_files = output_files()
            refresh()
            self.assertEqual(output_files(), expected_files)

            primary_bytes = catalog.read_bytes()
            primary = json.loads(primary_bytes)
            primary["models"].append({
                "slug": "added", "default_reasoning_level": "high",
                "supported_reasoning_levels": [{"effort": "high"}],
                "model_messages": {"instructions_template": "You are Codex, fixture.\nPrimary instructions.\n"},
            })
            catalog.write_text(json.dumps(primary), encoding="utf-8")
            preferred = refresh()
            self.assertEqual(preferred["catalog"]["added"], {"default_effort": "high", "efforts": ["high"]})
            preferred_instructions = preferred["models"]["added"]["instructions"]
            self.assertEqual(preferred["assets"][preferred_instructions]["origins"][0]["sources"],
                             ["models-manager/models.json#/models/3/model_messages/instructions_template"])
            self.assertEqual(saved.read_bytes(), saved_data)
            self.assertFalse((output / "assets" / (instructions + ".md")).exists())
            self.assertFalse((output / "upstream" / (upstream + ".md")).exists())
            catalog.write_bytes(primary_bytes)
            refresh()
            self.assertEqual(output_files(), expected_files)

            for data, error in (
                (b"invalid json", "Invalid model capture .*added.json"),
                (b'{"models":[{"slug":"different"}]}', "filename must match slug different"),
                (b'{"models":[{"slug":"added","model_messages":{"instructions_template":42}}]}',
                 "Expected a string or null for instructions_template"),
            ):
                with self.subTest(error=error):
                    saved.write_bytes(data)
                    before_failure = output_files()
                    with self.assertRaisesRegex(ValueError, error):
                        refresh()
                    self.assertEqual(output_files(), before_failure)

            for primary_supplies_slug in (False, True):
                with self.subTest(primary_supplies_slug=primary_supplies_slug):
                    catalog.write_bytes(json.dumps(primary).encode("utf-8") if primary_supplies_slug else primary_bytes)
                    saved.write_bytes(saved_data)
                    self.assertEqual(refresh()["sources"][saved_source], saved_hash)
                    before_failure = output_files()
                    with self.assertRaisesRegex(ValueError, "Remove .*added.json before using --retire-capture added"):
                        refresh(retire_captures=("added",))
                    self.assertEqual(output_files(), before_failure)
                    saved.unlink()

                    before_failure = output_files()
                    with self.assertRaisesRegex(ValueError, "Missing model capture .*added.json.*--retire-capture added"):
                        refresh()
                    self.assertEqual(output_files(), before_failure)

                    retired = refresh(retire_captures=("added",))
                    self.assertNotIn(saved_source, retired["sources"])
                    self.assertEqual("added" in retired["models"], primary_supplies_slug)
                    self.assertEqual("added" in retired["catalog"], primary_supplies_slug)
                    if primary_supplies_slug:
                        self.assertEqual(retired["models"]["added"]["instructions"], preferred_instructions)
                        self.assertEqual(retired["catalog"]["added"], preferred["catalog"]["added"])
                    self.assertFalse((output / "assets" / (instructions + ".md")).exists())
                    self.assertFalse((output / "upstream" / (upstream + ".md")).exists())

    def test_cli_retirement_only_acknowledges_named_captures(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog, supporting, modes = import_inputs(root, [{"slug": "gpt-5.5"}])
            output = root / "output"
            captures = output / "model-captures"
            captures.mkdir(parents=True)
            for slug in ("first", "second"):
                (captures / f"{slug}.json").write_text(json.dumps({"models": [{"slug": slug}]}), encoding="utf-8")
            importer.import_bundle(catalog, supporting, modes, output)
            manifest = output / "manifest.json"
            before = manifest.read_bytes()
            for slug in ("first", "second"):
                (captures / f"{slug}.json").unlink()

            command = [sys.executable, str(ROOT / "scripts/import-prompts.py"), "--catalog", str(catalog),
                       "--supporting", str(supporting), "--modes", str(modes), "--output", str(output),
                       "--retire-capture", "first"]
            failure = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(failure.returncode, 2, failure.stderr)
            self.assertIn("--retire-capture second", failure.stderr)
            self.assertEqual(manifest.read_bytes(), before)
            command += ["--retire-capture", "second"]
            recovery = subprocess.run([*command, "--rebuild-manifest"], check=True, capture_output=True, text=True)
            self.assertIn("Acknowledged capture retirement for first, second", recovery.stderr)
            self.assertEqual(set(json.loads(manifest.read_bytes())["models"]), {"gpt-5.5"})
            after = manifest.read_bytes()
            subprocess.run(command, check=True, capture_output=True)
            self.assertEqual(manifest.read_bytes(), after)

    def test_full_import_requires_explicit_recovery_for_an_unusable_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog, supporting, modes = import_inputs(root, [{"slug": "gpt-5.5"}])
            output = root / "output"
            manifest = output / "manifest.json"
            saved = output / "model-captures/added.json"
            saved.parent.mkdir(parents=True)
            saved.write_text('{"models":[{"slug":"added","model_messages":{"instructions_template":"Added."}}]}',
                             encoding="utf-8")
            importer.import_bundle(catalog, supporting, modes, output)
            expected = manifest.read_bytes()
            self.assertIn("added", json.loads(expected)["models"])

            conflicted = b'<<<<<<< HEAD\n{"version": 1}\n=======\n{"version": 2}\n>>>>>>> other\n'
            recovery_dir = output / ".recovery"
            for data in (None, conflicted, b'{"version": 1}', b'{"sources": []}', b'{"sources": {}}', b'\xff'):
                with self.subTest(manifest=data):
                    if data is None:
                        manifest.unlink()
                    else:
                        manifest.write_bytes(data)
                    before = {p: p.read_bytes() for p in output.rglob("*") if p.is_file()}
                    with self.assertRaisesRegex(ValueError, r"Cannot verify .*manifest\.json.*--rebuild-manifest"):
                        importer.import_bundle(catalog, supporting, modes, output)
                    self.assertEqual({p: p.read_bytes() for p in output.rglob("*") if p.is_file()}, before)
                    existing_backups = set(recovery_dir.glob("rebuild-*"))
                    importer.import_bundle(catalog, supporting, modes, output, rebuild_manifest=True)
                    self.assertEqual(manifest.read_bytes(), expected)
                    new_backups = set(recovery_dir.glob("rebuild-*")) - existing_backups
                    if data is None:
                        self.assertFalse(new_backups)
                    else:
                        backup, = new_backups
                        self.assertEqual((backup / "manifest.json").read_bytes(), data)

            manifest.write_bytes(conflicted)
            with self.assertRaises(json.JSONDecodeError):
                importer.import_bundle(saved, None, None, output, append_model=True)
            with self.assertRaisesRegex(ValueError, "--rebuild-manifest requires a full import"):
                importer.import_bundle(saved, None, None, output, append_model=True, rebuild_manifest=True)
            self.assertEqual(manifest.read_bytes(), conflicted)

    def test_cli_recovery_preserves_orphaned_prompt_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog, supporting, modes = import_inputs(root, [{"slug": "gpt-5.5"}])
            output = root / "output"
            saved = output / "model-captures/added.json"
            saved.parent.mkdir(parents=True)
            original = "You are Codex, fixture.\nAdded instructions.\n"
            captured = {"slug": "added", "model_messages": {"instructions_template": original}}
            saved.write_text(json.dumps({"models": [captured]}), encoding="utf-8")
            importer.import_bundle(catalog, supporting, modes, output)
            manifest = output / "manifest.json"
            previous = manifest.read_bytes()
            adapted = json.loads(previous)["models"]["added"]["instructions"]
            orphans = (output / "assets" / f"{adapted}.md",
                       output / "upstream" / f"{importer.digest(original)}.md")
            original_bytes = [path.read_bytes() for path in orphans]
            saved.unlink()
            command = [sys.executable, str(ROOT / "scripts/import-prompts.py"), "--catalog", str(catalog),
                       "--supporting", str(supporting), "--modes", str(modes), "--output", str(output)]
            recovery = [*command, "--rebuild-manifest"]
            guarded = subprocess.run(recovery, capture_output=True, text=True)
            self.assertEqual(guarded.returncode, 2, guarded.stderr)
            self.assertIn("--retire-capture added", guarded.stderr)
            self.assertEqual(manifest.read_bytes(), previous)

            conflicted = b"<<<<<<< HEAD\n" + previous + b"=======\n{}\n>>>>>>> other\n"
            manifest.write_bytes(conflicted)
            blocked = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(blocked.returncode, 2, blocked.stderr)
            self.assertIn("--rebuild-manifest", blocked.stderr)
            self.assertEqual(manifest.read_bytes(), conflicted)
            self.assertEqual([path.read_bytes() for path in orphans], original_bytes)

            recovery_dir = output / ".recovery"
            with patch.object(importer.shutil, "copyfile", side_effect=OSError("Backup failed")):
                with self.assertRaisesRegex(OSError, "Backup failed"):
                    importer.import_bundle(catalog, supporting, modes, output, rebuild_manifest=True)
            self.assertFalse(list(recovery_dir.iterdir()))
            self.assertEqual(manifest.read_bytes(), conflicted)
            self.assertEqual([path.read_bytes() for path in orphans], original_bytes)

            backups = {}
            for missing_manifest in (False, False, True):
                if missing_manifest:
                    manifest.unlink()
                prior_manifest = None if missing_manifest else manifest.read_bytes()
                completed = subprocess.run(recovery, check=True, capture_output=True, text=True)
                backup, = set(recovery_dir.iterdir()) - backups.keys()
                backups[backup] = prior_manifest
                self.assertIn(str(backup), completed.stderr)
                recovered = json.loads(manifest.read_bytes())
                self.assertNotIn("added", recovered["models"])
                self.assertNotIn("added", recovered["catalog"])
                self.assertNotIn("model-captures/added.json", recovered["sources"])
                self.assertEqual([path.read_bytes() for path in orphans], original_bytes)
                for path in orphans:
                    self.assertIn(str(path.relative_to(output)), completed.stderr)

            subprocess.run(command, check=True, capture_output=True)
            self.assertTrue(all(not path.exists() for path in orphans))
            for backup, prior_manifest in backups.items():
                backup_manifest = backup / "manifest.json"
                if prior_manifest is None:
                    self.assertFalse(backup_manifest.exists())
                else:
                    self.assertEqual(backup_manifest.read_bytes(), prior_manifest)
                self.assertEqual([(backup / path.relative_to(output)).read_bytes() for path in orphans],
                                 original_bytes)
