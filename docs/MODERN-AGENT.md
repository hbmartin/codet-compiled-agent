# Modern Codet

Codet is a C++17, single-agent terminal coding assistant targeting Mac OS X 10.4 PowerPC. Its interface follows a documented subset of Codex CLI conventions. It is a separate implementation; it does not read `~/.codex` or claim complete compatibility with official Codex.

The recovered C implementation remains available through `make legacy`. The modern CMake source list does not compile its RAG, SQL tools, routing, subagents, MCP, or recovery storage. Historical recovery evidence is retained.

## Build and test

Host prerequisites: CMake 3.20+, a C++17 compiler, Python 3.12+, curl 7.85+ development headers/library, OpenSSL, SQLite 3.24+, ncurses, and libedit development packages. Python is a development dependency, not a target application dependency.

```sh
make fetch-deps       # Explicit network step; SHA-256 verified
make test-foundation  # GoogleTest/GoogleMock and C text-helper regression tests
make test            # Build modern host executable and run all offline tests
make test-sanitize   # AddressSanitizer + UndefinedBehaviorSanitizer
```

The modern host executable is `build/host/codet`. Dependencies are source-pinned in `dependencies.lock.json`; CMake never downloads packages. `python3 scripts/fetch-deps.py --offline` reconstructs source trees using verified cached archives.

Host tests also require the `openssl` executable to generate fresh loopback TLS
certificates. Install the OpenSSL command-line package (for example, `apt install
openssl`), or configure `-DCODET_OPENSSL_EXECUTABLE=/absolute/path/to/openssl`.
CTest passes this executable to the integration suite. For direct Python test
runs, set `CODET_TEST_OPENSSL` to an absolute path or make `openssl` available on
`PATH`. Configuring and building the application does not require the OpenSSL CLI; executing TLS fixtures does. Cross builds do not require a host OpenSSL executable. Host unit isolation uses an explicit Python test command compatible with CMake 3.20; `-DCODET_UNIT_ISOLATION=ON` creates a fresh report for every invocation.

The Tiger build uses the existing pinned GCC 14.2/10.4u SDK image, with build utilities added in `cmake/Dockerfile.tiger`:

```sh
make fetch-tiger-deps # Explicitly fetch runtime sources and TigerPorts patches
make toolchain-image # Network-enabled build-tool installation, once
make tiger-sysroot   # Offline runtime dependency cross-build; can take several minutes
make                 # Default: modern PPC executable and GoogleTest test executable
make verify-tiger    # Static verification; never runs PPC code
make tiger-package   # build/dist/codet-tiger-ppc.tar.gz
```

Runtime libraries use the logical `/opt/tigr` prefix. Set `TIGERPORTS_PREFIX` consistently for `tiger-sysroot`, `tiger`, and `tiger-package` to use a different target installation. Header/library staging remains under `build/tiger-sysroot`; production code must never reference `/project` or compiler-container library paths. Compiler C++/GCC support is linked statically. Third-party C libraries remain dynamic TigerPorts prerequisites, including `curl-ca-bundle` for TLS trust.

Runtime sources and patches are locked to the TigerPorts revision in `tiger-dependencies.lock.json`. The sysroot manifest records versions, hashes, flags, installation prefix, and the recipe hash. OpenSSL uses statically linked GCC atomic support for 64-bit operations on PPC32. Curl uses the staged modern zlib, not Tiger's old system zlib. Builds record development-image package versions; target runtime verification is separate from reproducible cross-linking.

Tiger builds use a fresh `build/tiger-builds/<build-id>/native` directory. The
`build/tiger-current.json` pointer is published only after a successful build.
Verification and both packaging variants require this source-bound record;
legacy binaries must be rebuilt. It binds before/after source, dependency and
sysroot identities, effective compilers from configure-time metadata, configuration,
and executable digests. The compiler artifact works with normal toolchain variables
as well as cache variables. Older provenance formats require a fresh build.
Packages carry the frozen documentation, patch, notices and source/configuration
blobs from that build, even when packaging runs at a later checkout revision.

Compile/link supervision defaults to 1,800 seconds; configure retains a 600-second
limit. Select a positive recorded build budget with
`python3 scripts/tiger.py build --build-timeout 3600`. A timeout or interruption
records the outcome, cleans up the owned process group, and leaves the previous
current-build pointer unchanged. Fresh build trees are retained; they are not
reused or automatically pruned. While all Tiger build/verification/package
operations are stopped, unused noncurrent trees may be removed manually. Retain
the current tree and any trees needed by archived provenance.

Each verification/package invocation pins one build ID and provenance digest.
Static verification is stored inside that build's directory; another build
publishing a new current pointer cannot change an operation already in progress.
Sysroot identity is checked at admission and before publication, and copied
inputs are checked against their pinned digests. `CODET_DEPENDENCY_ROOT` selects
the same location for explicit dependency fetching and all Tiger consumers.

New Tiger builds use provenance format 3 and a version 2 sysroot recipe manifest.
The recipe manifest describes compiled pins, patches, settings, and outputs;
the complete distribution lock, including CA metadata and TigerPorts provenance,
is archived separately with the application build. Previous formats remain
historical and require a fresh compatible build before verification or packaging.
Package prefix decisions use digest-checked manifest bytes archived by that build,
so a transient change to the writable sysroot cannot select different contents.

Host configuration also honors `CODET_DEPENDENCY_ROOT`: a nonempty explicit
cache override wins, followed by a scoped normal variable from a parent/toolchain,
a committed derived selection, then a nonempty environment setting or source
checkout's `.deps`. Relative inputs resolve from the actual invoking process cwd,
not `$PWD`. Cache selections retain absolute paths. Normal variables are never
promoted into persistent overrides and do not replace a remembered derived pin.
A generated receipt commits derived selections only after project configuration
succeeds; failed first configurations, including `SEND_ERROR`, leave at most
provisional cache metadata that is rediscovered next time. A later generator
error can retain a validated selection. Automatic Ninja/Make regeneration reuses
committed selections regardless of its shell environment. Both an explicit empty
`-DCODET_DEPENDENCY_ROOT=` and `-UCODET_DEPENDENCY_ROOT` reset discovery.
Selection ownership and receipt metadata use internal version 3. Old owned records
are not migrated: nonempty owned records stop configuration with reset instructions.
Empty public values and `-U` reset before version validation, including obsolete
empty markers, and rediscover from the current environment/default. Use
`-UCODET_DEPENDENCY_ROOT` (or an untyped empty override) or recreate an old build directory.
Explicit cache assignments replace ownership metadata, so repeating an identical
`-D` value still overrides a provisional or committed derived selection. Literal
`$<...>` text in paths is preserved in receipts rather than evaluated.
An orphan receipt does not own a newly created cache. A nonempty explicit override
replaces a current receipt before that receipt is parsed; ordinary reuse still
requires a valid matching receipt and separate configuration-success witness.
Either artifact missing alone stops configuration; reset and reapply the desired
root to recover. Coherent provisional metadata with both artifacts absent may
rediscover after a failed first configure. Deleting both success artifacts is
indistinguishable from that provisional state, including when their entire
`CMakeFiles/` directory is deleted. Neither file proves that generation completed.
GUI value edits preserving managed help and PATH type become explicit only after
the previous private metadata and both success records validate. Ambiguous edits
require a reset or an explicit selection. Configure alone in cmake-gui or ccmake
does not write the success records. If an edit was already rejected, restore the
previous derived value shown in the error, Configure, Generate, and then edit again (ccmake may need
a second Configure before enabling `g`). Before the first edit, Generate after a
successful initial Configure. If this cannot succeed, run plain `cmake` or
`ccmake` with `-DCODET_DEPENDENCY_ROOT=/absolute/path`. The `cmake-gui` executable
does not accept `-D`: use Remove Entry for `CODET_DEPENDENCY_ROOT`, then Add Entry
with the same name, type PATH, the desired absolute value, and ordinary descriptive
help. This makes the selection explicit. Do not change private metadata. Clearing the GUI value resets
discovery even if its help and type remain unchanged. A corrupt current receipt produces
an identifying reset diagnostic. Missing
dependencies report the selected root; provisioning must use that same root,
for example `CODET_DEPENDENCY_ROOT=/absolute/path python3 scripts/fetch-deps.py`.
The sysroot cache conservatively includes build-helper bytes. PR #63's helper
cleanup therefore invalidated older cache keys once without changing sysroot
format 2; schema compatibility is not a cache-reuse promise.
Application-build admission requires its dependency lock's compiled pins and
patches to match the sysroot recipe before creating a build directory. Verification
and packaging compare the archived lock with the archived pinned manifest, never
reinterpret a frozen build using the current checkout's distribution policy.
Missing or legacy sysroots require `python3 scripts/tiger.py sysroot`, then a fresh
application build.

For a portable distribution, explicitly fetch the pinned Mozilla CA data with
`make fetch-tiger-deps`, then run from the repository root:

```sh
python3 scripts/tiger.py package-portable
# An identical copy of the pinned bundle may be selected explicitly:
python3 scripts/tiger.py package-portable --ca-bundle "/path with spaces/cacert.pem"
# Optional additional notices supplement the required notices:
python3 scripts/tiger.py package-portable --extra-license "/path/toolchain-NOTICE.txt"
```

The helper validates inputs before static verification and offline packaging.
It resolves external dependency directories explicitly, including symlinked
`.deps` in Git worktrees. Source and selected external files are mounted
read-only. Both variants fail if required notices are missing or empty; the
portable distribution includes the MPL-2.0 text, GCC GPL text and Runtime Library
Exception. Custom distribution CA bundles are rejected: the selected Mozilla
bundle must match its lock digest and every certificate must parse.

The output is `build/dist/codet-tiger-ppc-portable.tar.gz` plus a SHA-256 sidecar.
Archive timestamps and ownership are normalized to the producing source commit.
Repeated packaging of the same frozen verified build is deterministic. Complete
audit material includes original checkout paths, build IDs and configuration;
archives and rebuilt binaries are not claimed byte-identical across different
checkout locations or independent builds.
The archive includes executable-relative runtime libraries and terminal data.
Extract the folder and use `./codet`; keep it together. The launcher follows
symlinks, preserves the working directory, and preserves explicit `TERMINFO` and
`CODET_CA_BUNDLE` settings. An explicit runtime CA bundle replaces default origin
and supported HTTPS-proxy trust directories; certificate and hostname verification
remain enabled. Known backends without a directory trust facility need no such
store disabled; unknown/ambiguous capabilities and real trust-setting failures
produce an explicit permanent error. Proxy trust options are skipped when HTTPS
proxy support is unavailable. No TigerPorts or Developer Tools installation is required by the
portable launcher. Acceptance records dependency inspection as unavailable when
`otool` is absent. Cross-build/static verification and owner-run Tiger acceptance
remain separate requirements; host fixture tests do not establish target support.

## Command contract

```sh
codet --ui line
codet --ui curses
codet exec 'explain this repository'
printf '%s\n' 'explain this repository' | codet exec
codet exec --json 'inspect this code'
codet exec --output-format json --output-schema answer.schema.json 'answer the question'
codet exec -o answer.txt 'inspect this code'
codet resume SESSION_ID
codet exec resume --last 'continue'
codet exec fork SESSION_ID       # Creates a branch without invoking the model
codet sessions
codet export SESSION_ID --output-format json
codet repair SESSION_ID                  # Inspect derived-cache/recovery problems
codet repair SESSION_ID --provider-cache # Back up and reset derived provider wire state
codet repair --last --recovery           # Back up and normalize recovery metadata
codet memory consolidate
codet doctor
```

No subcommand starts the interactive UI when stdin/stdout are terminals, otherwise it uses headless operation. `exec` always runs headlessly. A missing prompt or `-` reads stdin; a prompt plus piped stdin combines both. Input is bounded to 1 MiB. Headless operation never asks for approval. Background shell jobs live only for the current Codet process and are stopped when it exits.

`-p/--profile` selects a configuration profile, not a provider. Use `--provider`. `-m`, `-C`, `-c key=value`, `--add-dir`, `--allow`, `--deny`, `--max-turns`, `--ephemeral`, and `--color` are supported. `--skip-git-repo-check` is accepted because Codet does not require a Git checkout. OS sandbox flags are rejected explicitly. Actual `--help`/`-h` and `--version` flags take precedence over other invocation errors; help wins if both occur. Option values still consume flag-looking words (`--model --help` selects that model), and `--` makes later tokens literal prompt text.

Text output sends only the final assistant answer to stdout. JSON output is one Codet result object with session ID, status, result, structured output, and token usage. JSONL is a versioned compatibility subset with `thread.started`, `turn.started`, `item.started`, `item.updated`, `item.completed`, `turn.completed`, and `turn.failed`. Items cover assistant messages, commands, file changes, web search, and `codet.tool`. Partial text uses the documented `text_delta` extension. `codet.compacted` reports context compaction. This is not the app-server JSON-RPC protocol. Progress and diagnostics go to stderr.

Interactive approval targets, questions, answers, commentary, progress, and ordinary stderr diagnostics use the same human-display escaping policy, including redirected stderr. Text-mode `exec` answers and text exports use it when stdout is a TTY. Printable Unicode, LF, and TAB remain readable; human CRLF pairs become LF, and lone CR, unsafe controls, and malformed bytes are escaped. Diagnostic truncation keeps complete UTF-8 characters and byte-escape tokens. Redirected text answers and exports, requested output files, JSON/JSONL, and structured provider-error body/base64 data keep their data bytes. Diagnostic budgets count the escaped representation. Exhausted buffers discard new input before scanning or allocating an escaped copy; internal rendered-text paths avoid repeated sanitization during delivery and replay.

Required headless stdout uses checked descriptor writes and does not place records in C/C++ stdio buffers. Writes are capped at `INT_MAX`. Blocking pipes use readiness waits of at most 100 ms and chunks no larger than their runtime `PIPE_BUF`; cancellation is checked around waits and writes, including short and interrupted writes. Cancellation during required output stops delivery with status 130 and suppresses subsequent stdout records. A provider cancellation can still publish its existing final failure event to a writable sink; that best-effort report never waits for pipe readiness. Descriptor flags and global stdio buffering are unchanged. Other failures, including a full nonblocking pipe, exit with status 1 and stop further stdout records. A JSONL stream can end within a partial record; bytes already accepted by the descriptor cannot be withdrawn, but failed records are not replayed by later flushing or shutdown. Each JSONL record is checked immediately. Text exports use a bounded 64 KiB staging buffer and explicit final delivery; destruction discards any unpublished tail. Interactive line mode attempts later display writes after a failure, but a lost reply changes an otherwise successful exit to status 1. Cancellation and propagated operation errors keep their existing nonzero status. Keyboard echo and ordinary diagnostics remain best effort. A failure to deliver the completion notification does not change a successfully completed session back to failed.

Human-facing provider errors escape unsafe terminal controls in both terminal displays and redirected stderr, preserving printable Unicode, newlines, and tabs. Structured errors keep the original valid-UTF-8 `body` or the existing `body_base64` representation for other bytes. Preserved-file emergency output formats the complete escaped path, but does not wait for a full nonblocking descriptor to become writable and cannot guarantee delivery.

The v1 event fixture is `tests/fixtures/events-v1.jsonl`; integration tests compare its complete sequence and payloads after normalizing only generated IDs and the temporary workspace. `thread.started` carries `thread_id`; item events carry `item` with a stable per-item `id` and `type`. Assistant items contain `text` or `text_delta`. Tool items contain `tool`, `status` (`in_progress`, `completed`, or `failed`), then `output` and `metadata` on completion. Command items also contain `command`. `turn.completed` contains aggregate `usage` token counts; `turn.failed` contains `error.message`. Consumers must tolerate extra fields and the documented `codet.*` extensions. These event names and fields form the frozen subset; no exhaustive Codex compatibility is claimed.

Exit codes: 0 success; 1 execution failure; 2 invalid invocation/configuration/schema; 130 interruption. A shell command failure that the model handles does not itself force a failed overall run. `--output-schema` accepts object schemas using Draft 7 and local references only; external schema fetching is disabled. The model must produce a validated `StructuredOutput` call. `--output-last-message` independently writes the final answer.

## Configuration and credentials

State lives under `CODET_HOME`, otherwise `~/.codet`. Main settings are in `config.toml`; `-p work` overlays `work.config.toml`. Explicit command-line overrides win. Trusted project `.codet/config.toml` files load from the project root toward the current directory. A project must be listed in the global `trusted_projects` array before its executable hooks/configuration are loaded.

```toml
provider = "openai" # codex, anthropic, google, ollama also supported
model = "your-model-id"
permission_mode = "default" # plan, accept-edits, bypass
approval_policy = "on-request" # or never
ui = "auto" # curses or line
max_turns = 100
max_output_tokens = 8192
context_tokens = 65536
tool_output_limit = 65536
connect_timeout_seconds = 20
stream_idle_timeout_seconds = 120
request_timeout_seconds = 0 # explicit total cap; 0 disables it
project_doc_max_bytes = 32768
memory_context_max_bytes = 8900
trusted_projects = ["/path/to/trusted/project"]
allow = ["exec_command(make test*)"]
deny = ["exec_command(rm*)"]

[providers.openai]
api_key = "{env:OPENAI_API_KEY}"
base_url = "https://api.openai.com/v1"

[keybindings]
submit = 10
quit = 4
backspace = 127
```

Provider streams have no implicit total timeout. The idle timer includes waiting for the first response bytes and resets on received body bytes, including streaming keepalives. Connection and cancellation checks are independent. An explicitly configured positive `request_timeout_seconds` remains a total request limit; nonstreaming web and credential operations retain finite limits. Partial model streams are not automatically replayed after transport failure. Google parameterless tools omit optional parameters. Every adapter omits an empty optional top-level tools array, including compaction requests. This is compatibility hardening, not evidence of a verified live API rejection.

Credentials resolve from provider configuration, environment, then the private Codet key store. Supported variables are `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`/`GOOGLE_GENERATIVE_AI_API_KEY`, and optional `OLLAMA_API_KEY`. Ollama defaults to its native `/api/chat` endpoint. URLs are provider API bases; Codex's override is the complete Responses endpoint. Reasoning effort is passed to Codex/OpenAI and Anthropic; unsupported Google effort overrides fail explicitly. Model defaults are fallbacks, not account-availability guarantees; use `--model` for the model available to your account.

```sh
codet login --import /explicit/path/to/auth.json
codet login --import /explicit/path/to/claurst-codex-tokens.json
printf '%s' "$OPENAI_API_KEY" | codet login --with-api-key --provider openai
codet login status
```

Import supports the `tokens` object in a Codex auth file or Claurst's flat Codex-token object. Source files are never modified. Native sign-in and account switching are deferred. Refresh is serialized with a cross-process lock and atomically persists rotated credentials. Failed refresh asks for fresh import; it does not downgrade to an API key silently. Use `--provider openai` or another retained API-key provider explicitly for fallback. Subscription endpoint compatibility is not a public API guarantee and requires target acceptance.

Session IDs are UUIDs. SQLite schema versions migrate forward; newer unknown versions are rejected. Completed tool results are recorded before the next model request. Recovery places exactly one result immediately after each assistant tool-call batch, preserving completed journal results and distinguishing never-started calls from uncertain effects. It repairs live interrupted turns, older misplaced outcomes, resume and fork without re-executing tools. Snapshot loads/exports and fork parents are repaired in memory without modifying live journals. Persisted recovery requires a private per-session advisory ownership lock; concurrent resume is rejected, and the owning invocation keeps its lock through cleanup. Runs reload current state after acquiring ownership. Forks freeze a repaired snapshot into a new session and do not replay parent calls. Repairs are transactional and idempotent; ambiguous IDs and corrupt completed records fail explicitly. Invalid UTF-8 in diagnostic/result text is replaced at serialization boundaries, and unexpected turn errors do not terminate the REPL. For fresh, resumed and forked sessions, one resolver applies provider/model selection uses explicit CLI fields, then fields present in the selected profile, then the stored session selection, then configured defaults. Unrelated settings do not change selection. A model-only override retains the saved provider. Changing provider without an explicit model selects its configured model or built-in fallback. A matching top-level configured provider/model pair takes precedence over its nested provider model; selecting the same provider retains its saved model. `model_provider` is normalized once as an alias for `provider`; `provider` is authoritative when both appear in the same layer. `--ephemeral` uses a private invocation directory for the session database, all automatic output captures, and automatic image artifacts. Configuration, credentials and readable memory still use `CODET_HOME`; requested file changes, memory updates and credential operations remain persistent. Private read_file paging works in every mode for referenced captures inside the active temporary capture root. Image replay validates the active artifact root. Cleanup runs SessionEnd, stops owned processes, closes captures, then removes the temporary directory, reporting cleanup errors without changing the invocation result.

If a saved Codex session uses a model your account no longer offers, choose a supported
model when resuming or forking. Resuming saves the override to the same session. Forking
saves it to the new branch.

```sh
codet --model gpt-6.2-sol resume SESSION_ID
codet --model gpt-6.2-sol fork SESSION_ID
```

## Tools, permissions, and customization

`repair` is an offline maintenance command: it acquires the session lease and never contacts a provider or runs tools. Inspection without repair flags changes no session rows. Mutating repairs first write a private backup under the invocation state directory's `repairs/`, then commit atomically. Provider repair resets derived wire history while preserving transcript and tool journal. Recovery repair also resets that wire history after normalizing trusted portable references and preserving reconstructed facts or explicit unknowns. Missing checkpoint archives remain identified across turns, compaction and forks; missing history never authorizes replaying an old effect. Corrupt canonical messages or ambiguous current journal records still require restoring trustworthy data. If a newly received assistant reply cannot be saved, a private uncommitted response receipt is retained when storage permits, and the failure reports its path. Receipt tool calls have not run and are never dispatched automatically.

See [Codex tool contracts and native Tiger computer use](CODEX-TOOLS.md) for the complete interface, permission behavior, image budgets, asynchronous interaction, compatibility break and native APIs. The model-facing surface uses exec_command/write_stdin, apply_patch, view_image, plans/questions and clock tools, plus a capability-gated computer namespace. read_file is available in every mode for narrowly scoped private context; ordinary workspace reads remain Plan-only. Legacy utility/edit/task names and aliases are removed.

The agent uses embedded per-model Codex instructions with Tiger-specific capabilities and
authorization facts. See [captured prompt provenance, adaptations and compaction](PROMPTS.md).
Small context settings must accommodate the full fixed prompt and tools; insufficient space
produces a diagnostic instead of silently truncating instructions or repeatedly compacting.
Admission includes request overhead and the configured output reserve. Diagnostics distinguish
fixed context, oversized human input and oversized summaries and show the estimated minimum
`context_tokens`. The default is now 65536; max_output_tokens remains 8192 and tool_output_limit remains 65536. Task-plan context refreshes each request without reloading project documents. The view is at most 8 KiB, prioritizes active then pending then completed steps, retains original step numbers and names the full saved file. New serialized plans above 1 MiB are rejected before state changes; larger legacy plans remain available through paging.
Tool previews are bounded once per batch and persisted; later requests keep already-sent previews unchanged until compaction. Full outcomes remain in the tool journal, with complete private archives under artifacts/results/SESSION/MESSAGE.json before reduction. Fresh file pages remain contiguous and are sized before dispatch; they are never replaced by head/tail excerpts with source continuation cursors. Oversized legacy pages can retire with their completed batch into archives. Legacy excerpts direct inspection to the archived page instead of exposing misleading source cursors. Projections retain direct capture references, action/recovery status, paging controls and bounded capture/post-action diagnostics.

Sizing uses the complete provider history: global wrappers are counted once, and coalesced
roles retain their actual encoded shape. A fitting full history preserves fresh output without
creating archives. During a tool batch, admission reserves future result envelopes and measures each completed sibling once; if space is needed before the next dispatch, eligible siblings are archived and reduced to their portable minimal envelopes. Call-suffix reserves and reader/plan counts are precomputed, and unchanged dynamic context reuses its assembled system prompt. Otherwise, one combined minimum history reserves unchanged previews,
human steering, call arguments and contiguous file pages. Remaining bytes are shared by new
clippable outcomes using their wire-payload contributions, followed by an exact final check.
Sizing counts each wire item or added block through a measurement sink without retaining
an aggregate wire-history object. Preparation reuses measurements until its inputs change. Responses custom-call tracking follows the calls actually emitted for that provider.

Automatic compaction is considered at 80% of the usable history budget after fixed instructions, tools and output reserves. This trigger is independent of preview sizing: new previews use the hard allowance. Text accounting shares provider message shaping and counts assistant text/items/replay once as transmitted, excluding storage-only fields; image encoding retains its separate budgets. It retires older history when possible; if the newest completed batch alone cannot fit, the whole call/result group and associated replay are replaced with a bounded checkpoint. Latest human steering, unresolved recovery outcomes and execution-session IDs remain explicit. Full records are archived and indexed before publication; cancellation, provider errors and failed publication retain durable history. Already-compacted continuations may use the remaining hard budget without repeated compaction. Ordinary optional summary failures produce a diagnostic and permit continuation only after a fresh hard-capacity check; optional compaction is not retried in that turn. If newly published index context makes the fallback too large, preparation may promote once to a required checkpoint, sharing the hook invocation and two-summary attempt limit. Explicit PreCompact stops, cancellation, storage failures and hard overflow still stop safely. Execution facts are coalesced and refreshed in a request-only runtime message, leaving the system prompt stable; new checkpoint prose never embeds a live process status. Only currently owned live handles are reported as running. Live snapshots exceeding 2 KiB use one replaceable private `runtime/SESSION.execution.json` file and include a content digest. Anthropic signed epochs append compact deduplicated runtime updates, including handle retirement, instead of another full system prompt. Committed checkpoint recovery sets exceeding 2 KiB use immutable registered archives published with the checkpoint; optional checkpoint_state message metadata carries unresolved facts across later compactions, fork and relocation. Original image-bearing messages are archived before their retained presentations lose attachments, and those presentations carry the original reference. Checkpoint selections preserve source order and deduplicate hook/image selections. Archives are immutable by message identity and validated publications are reused across retries with a bounded 256-entry process-local cache.

Execution checkpoints include every owned session whose terminal output has not been collected:
`running`, `awaiting_output` with a known exit code, or `unknown` with a bounded diagnostic.
Status collection does not consume output. Ordinary observation failures and eviction produce
`unknown`; cancellation and fatal resource failures still propagate. Process retention limits
remain bounded, and persisted IDs never become live handles after resume. Archive identity
excludes only the top-level `previewed` flag. Legacy archives with either boolean value compare
using that same normalization without rewriting their bytes; changed content remains an error.

Development measurement: `make benchmark` reports append serialization, database/WAL size, timing, peak RSS and I/O block counters for growing transcripts in both durability modes, plus repeated capture flushes. It asserts linear serialized append bytes and zero whole-store scans during ordinary flushes. `codet_persistence_bench inspection` retains directory rescan and archive-publication measurements. Directory work remains proportional to pages times the scanned subset. Host results do not establish G4 performance.

`codet_persistence_bench history` adds 100/300/1000 mixed custom/function tool results and
records wire parts encoded, zero aggregate wire items, sizing/projection time, textual bytes and peak RSS. These host
measurements do not establish Tiger responsiveness or the 512 MB machine budget.
`codet_persistence_bench provider` measures append-only updates with 1 MiB and 9 MiB provider
states, changed-part serialization, and the single-session 8 MiB serialized-payload cache cap.
Capture measurements cover both 40 and 64 retained files, repeated flushes and repeated closes;
ordinary close accounting uses targeted active-row checks rather than directory enumeration.

Summary generation retains the configured output allowance and an 8 KiB visible-prose maximum. The conservative escaping-derived target is advisory: summaries are accepted using actual serialized continuation size. A genuinely oversized summary gets one smaller-target retry, counted in usage and request limits, with one PreCompact hook invocation. Empty or exhausted responses fail without replacing history. Manual compaction shares these rules and does nothing when no history can be reduced.

SQLite schema 7 stores ordered message rows, session metadata, tool journals and provider conversation parts separately. Append and revision operations serialize changed messages only. Tool completion, its transcript result and associated references commit atomically; compaction publishes a replacement history generation after required archives exist. The portable capture/result registry, fork inheritance, relocation behavior and paged indexes/SESSION.results.jsonl inspection remain. See [migration and restore instructions](RELIABILITY-MODERNIZATION.md#schema-7-and-restore).

Retired image occurrences are archived in a versioned JSONL observation ledger before history replacement. Checkpoints retain references; protected images that have not yet been delivered survive compaction until their first request. Later image input can be explicitly reloaded. Inspection allowances refresh before each tool
in a batch and reserve pending plan/index growth. Pages use provider wire-payload bytes rather
than stored Message JSON; byte-page offsets remain contiguous, including UTF-8 text.

Schema-5 reference backfill skips malformed JSON and incompatible message shapes one row at
a time, leaving the original transcript/journal bytes untouched. Other sessions can open;
loading a corrupt session or reconciling a corrupt completed call retains its existing error.
SQLite read/publication failures still roll back migration and fail startup, allowing retry
after the database problem is repaired. Schema 6 subsequently migrates versions 1–5 after a
private consistent backup; see the migration and restore instructions above. Upgraders serialize
on a private `.migration.lock` outside session ownership locks and recheck the version before
backing up. Waiting for a migrator is interruptible and is not limited by SQLite's ordinary
five-second busy timeout. Current-schema WAL readers do not acquire a migration write transaction.

Provider parts are validated on write and load. A malformed cached conversation produces a
specific bounded error while leaving its stored bytes and transcript untouched. Automatic
repair of existing archive-identity conflicts or corrupt provider caches is deferred. Provider
persistence compares references instead of repeatedly copying the full epoch; the snapshot
cache holds one session with at most 8 MiB of serialized payload. Larger states use row-by-row
comparison. Cache publication follows a successful commit. Durable completion commits its
status without an extra durability-barrier transaction; fast completion retains the FULL barrier.

Active-turn steering retains its classification across completion, so `/memory consolidate`
accepted as steering remains model text in its follow-up turn. Explicit active `/quit`, `/new`
and `/permissions` controls retain their behavior. Worker events and approval/question requests
have turn ownership; error cleanup drains diagnostics and outcomes and expires unanswered
requests before another turn. An expired request cannot consume the next line of input.

Instructions select AGENTS.override.md, AGENTS.md, or fallback CLAUDE.md per directory, retaining bounded includes. Skills list names, descriptions and exact SKILL.md paths for lazy inspection. Markdown memory previews are bounded separately; explicit memory consolidation uses patches. Session/credential/permission controls remain application controls without an OS shell sandbox.

Path rules are tool-specific and match normalized lexical/canonical aliases and rule-authored globs, resolving relative spellings and fixed symlink prefixes. Workspace and canonical filesystem prefixes are literal, including `[`, `*`, `?` and backslashes in workspace names. Parsed rule syntax is cached until allow/deny configuration changes; filesystem resolution is shared within one decision and refreshed for every operation. Leading wildcard rules such as `read_file(*secret*)` also cover matching paths outside the working directory, including added roots and bypass mode. Directory listings check each returned entry; a read_file rule does not restrict an approved exec_command shell command. Denials are checked before hooks and after input rewriting.

Instructions load Codet-home guidance first, then repository root to working directory. Each directory selects one file in order: `AGENTS.override.md`, `AGENTS.md`, `CLAUDE.md`. This replaces combined AGENTS/CLAUDE loading. Documents retain with bounded/cycle-safe `@include path` and `@path`. Includes stay inside the repository or Codet home. The complete Codet instruction chain (global/project/includes) uses `project_doc_max_bytes`, default 32 KiB, with UTF-8-safe truncation and stderr diagnostics rather than failing on oversized files. Automatic memory previews use a separate 8,900-byte default budget, deterministic file order and at most 200 files; source paths allow explicit retrieval through the active inspection tools. Both budgets allow 0 to disable loading and values up to 1 MiB. read_file streams bounded pages; byte_offset/byte_limit support long lines without loading the whole file. Source files are never truncated or changed. Skills are discovered in `.codet/skills`, `.agents/skills`, and `.claude/skills` from the working directory back to the repository root, then Codet home's `skills` and user `~/.agents/skills`. Nearest project names win; within a directory Codet precedes agents, then Claude. Entries are sorted, canonical paths deduplicated, and symlink roots/entries/files excluded. There is no recursive crawl. Discovery examines at most 100 skill documents with an 8 KiB metadata-read limit each and a separate 16 KiB catalog budget. Plain, quoted and literal/folded scalar frontmatter names/descriptions are supported; unsupported metadata falls back to the directory name with a diagnostic. Only the catalog is automatically included; bodies and support files load lazily. Missing optional discovery locations are normal. Filesystem status, enumeration and canonicalization failures are diagnosed once per distinct error and skipped locally, preserving collected guidance and other roots. Canonical catalog paths remain inspectable through stable OS/user-home aliases, while advertised descendant symlinks and changed anchors remain denied. Advertised skills and their support files, memory Markdown, the active saved plan, the active image index and referenced captures/results can be inspected with read_file in every mode, including headless runs without shell approval. Other workspace read_file operations remain Plan-only, even in bypass mode. The private exceptions never override explicit denies. Fresh path classification follows hooks and callbacks; canonical containment and symlink checks are repeated immediately before reading through the validated open handle. Durable Markdown memory uses read_file and patches; consolidation runs only through an explicit request. Positional and piped consolidation input is appended to the fixed consolidation instructions.

Custom prompt commands live in global `commands/NAME.md` or trusted project `.codet/commands/NAME.md`; `$ARGUMENTS` is textual substitution, never shell evaluation. Interactive built-ins include `/help`, `/quit`, `/sessions`, `/new`, `/name`, `/export`, `/permissions [MODE]`, and `/memory consolidate`. `/permissions` shows the active mode; `/permissions default|plan|accept-edits|bypass` changes it immediately for the current invocation. It does not write configuration. Both terminal modes keep the permission mode visible separately from progress. Streaming progress clears on success, failure and interruption.

Native terminal streams use private duplicated descriptors and an acquisition-time cleanup sink. Final cleanup checks foreground ownership before native teardown. When another process group owns the terminal, private streams detach before curses/libedit release and Codet skips restoring its saved modes; foreground modes and queued input remain untouched. Detached PTYs without job-control information retain existing restoration behavior. Routine active-mode restoration continues to obey normal SIGTTOU job control. Cleanup releases native handles without changing the process standard descriptors and preserves signal masks.

`request_user_input` provides synchronous Plan-mode questions. Both terminal interfaces also accept asynchronous questions and incoming messages while the agent works; headless tools requiring answers are unavailable. See `CODEX-TOOLS.md` for the question IDs, answer structure and delivery boundaries.

Hooks are trusted executable configuration. Supported events: `SessionStart`, `SessionEnd`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `PostToolUseFailure`, `PermissionRequest`, `PreCompact`, and `Stop`. Each event remains an array of entries with `command`, optional glob `matcher`, `timeout_ms`, and `on_error="stop"|"warn"`. Input is JSON on stdin. Hook capture gives stdout and stderr each `tool_output_limit` bytes (64 KiB each by default, 128 KiB combined retained prefixes). Both channels are fully drained and keep independent truncation flags. Successful stdout truncation is ignored for SessionEnd and PostToolUseFailure because those events do not interpret stdout; stderr truncation remains a warning. Truncated interpreted stdout is a hook failure. Exit 2 always vetoes control events, with a fallback reason when stderr is empty. Ordinary shell and PTY output remains combined.

Hook interpretation follows the supplied Codex CLI behavior within this event subset:

| Event | Successful output and explicit control |
|---|---|
| SessionStart | Plain stdout or `hookSpecificOutput.additionalContext` becomes persisted context; JSON `continue=false` stops startup. |
| UserPromptSubmit | Plain stdout/context becomes persisted context; `decision="block"` or `continue=false` stops the prompt. |
| PreToolUse | Plain stdout is ignored. A deny blocks; an allow may supply object `updatedInput`, which is reauthorized. |
| PermissionRequest | A valid `hookSpecificOutput.decision` with `behavior="allow"` or `"deny"` answers approval; Codet’s previous `permissionDecision` spelling remains an alias. Failures never grant approval. |
| PostToolUse | Context and explicit blocking feedback are returned with the completed action; `action_completed=true` prevents confusing hook feedback with an unexecuted action. `continue=false` journals that outcome, halts the turn and reconciles remaining calls. |
| Stop | Blocking feedback returns to the agent loop, with the existing three-block guard; `continue=false` ends processing without another model request. |
| PreCompact | JSON `continue=false` stops the turn; execution errors stop the turn by default. |
| SessionEnd / PostToolUseFailure | Diagnostic-only; no control effects. |

Control hooks default to `on_error="stop"`: execution failures, timeouts, malformed decisions and truncated interpreted output stop the current turn. `on_error="warn"` makes these failures diagnostic-only. A successful empty response is neutral. Valid vetoes and exit 2 always block even in warn mode, with a fallback explanation for reasonless vetoes. SessionEnd and PostToolUseFailure remain diagnostic-only. Post-action failures retain `action_completed=true`; the affected result is journaled before remaining calls are reconciled. Cancellation and resource failures retain their existing propagation. Invalid configuration is rejected before session creation.

SessionStart input includes `source`: `startup`, `resume` or `fork`. Only SessionStart matches a nonempty glob `matcher` against that source; absent/empty matchers select every start. Tool-event matchers still select tool names. Each invocation appends its newly accepted context in order, even when identical to earlier context; resume/fork inherit history without redispatching its original startup hook.

Invocation lifecycle hooks run for headless and interactive agent use, including promptless fork. Once SessionStart is attempted, SessionEnd is attempted exactly once with the same captured session ID, including after failure or interruption. `/new` does not introduce another lifecycle pair. End-hook cleanup uses a separate cancellation context and a ten-second total budget; failures include their diagnostics on stderr without replacing the run result. Curses is restored before buffered cleanup diagnostics are printed. During the invocation, hook, instruction, recovery and process diagnostics use the terminal transcript in curses and stderr in line/headless operation. Curses also retains a bounded live-diagnostic replay buffer. After restoration, it prints live diagnostics followed by SessionEnd diagnostics exactly once, on success, failure and interruption. Each buffer has its own `tool_output_limit` budget, including labels, newlines and an explicit UTF-8-safe omission notice. SessionEnd delegates its diagnostic budget to the shared cleanup collector instead of independently capping messages twice. Successful stderr produces a warning; only actual hook failure is labeled "cleanup failed". No persistent diagnostic log or raw-export interface is added.

## Verification boundary

Host tests use fixtures, temporary files, controlled subprocesses, PTYs, and a loopback HTTP server. They do not use real credentials or paid requests. The PPC test executable uses the same GoogleTest/GoogleMock sources and compiler as the application. See `TIGER-ACCEPTANCE.md` for the owner-run target procedure. Passing a cross-build is not evidence that Tiger, subscription access, terminal behavior, or live provider APIs work at runtime.

`make analyze-modern` runs Clang-Tidy, Cppcheck and Clang Static Analyzer using a separate `build/modern-checks` compilation database, with reports under `build/modern-checks/analysis`. It requires Clang (`MODERN_CC` and `MODERN_CXX` select its drivers; `CODET_CLANGXX` remains an alias for the C++ driver) and does not reuse or change the host GCC build cache. See [modern analysis setup and enforcement](MODERN-ANALYSIS.md). The complete host developer image includes Clang/Tidy 18, pinned Cppcheck 2.22.0 and Python prerequisites; build it from the repository root with `docker build -f cmake/Dockerfile.host-tests -t codet-host-tests:local .`. Analysis targets configure only; application/test builds remain explicit.

Process jobs establish a private process group before execution. Darwin latches its one-shot kqueue exit observation independently of cleanup; Linux uses non-reaping waitid observation. Descendant cleanup occurs before reaping the leader, and repeated stop/destruction of completed jobs sends no signals. Startup uses an absolute command deadline and a five-second setup safety bound; expiration never releases the child to execute. Command timeout remains tool/process status 124, including timeout during startup, while genuine setup failures are separate errors. Interrupted handshake operations retry, cancellation retains status 130, and child commands reset inherited signal dispositions (including SIGHUP) and clear the signal mask. Confirmed ownership loss immediately invalidates signaling. Completion is observed before forced termination, preserving already-exited status; expiry before stop or during its grace period records 124. Job-specific observation/cleanup failures are reported with the handle and do not prevent unrelated starts while capacity remains. Failed cleanup retains ownership and counts toward the 64-active-job limit until reaping or confirmed ownership loss. Shell sessions use numeric model-facing IDs and explicit unknown/completed-session errors. Failed internal process cleanup stays private and continues to count against active capacity until reaping succeeds; completed retained processes are bounded to 64 records and 4 MiB. Successful foreground commands and hooks remove their records after collection. Stop and shutdown attempt termination even if observation or capture fails while ownership remains valid. Already-observed completion wins; timeout status 124 and interruption 130 remain unchanged. Job-local standard exceptions are isolated with their original causes; cancellation, allocation and typed native process resource failures propagate during normal operations. Cleanup signal/reap failures retain ownership for retry; shutdown attempts every owned job and reports failures. Managed jobs are intended to end with Codet; these process-group controls do not confine commands that deliberately escape their group.

### Retained command output and portable search

Shell, PTY and non-shell automatic output captures share a private managed store under `CODET_HOME/tool-output`, or the temporary invocation directory under `--ephemeral`. Capture begins only when output would be omitted from the final preview, including UTF-8 replacement expansion or hook feedback. Small complete results create no capture file and cannot evict older captures. The initial prefix is transferred exactly once; files preserve original bytes. New captures retain the first 8 MiB each. The coordinated store permits 64 MiB total and at most 64 completed files; active captures are locked against eviction and oldest completed files are evicted first. Existing regular `capture-*.txt` and legacy UUID `.txt` files count toward the same limits without renaming or rewriting their contents. Legacy per-file sizes are grandfathered, with their full size charged to the store. Unreadable regular files are conservatively counted and skipped for eviction. Symlinks and unexpected directories are diagnosed and skipped without following or recursively removing them. Store-wide failures remain capture failures.

Writes stage in bounded 64 KiB batches, coordinating quota checks and writes under the cross-process lock per flush. Explicit write_stdin publication and completion flush partial batches; internal process observation does not rebuild previews or flush unchanged output. The exec wait loop uses status-only observations and publishes one raw snapshot for final tool rendering. Incomplete live UTF-8 remains deferred without false omission counts or capture notices; accumulation uses incremental display accounting. Created captures receive one completion sync. Completed jobs retain only bounded raw windows, with actual retained buffer capacities charged against the 4 MiB/64-record history budget. Hook stdout/stderr capture stays separate and bounded.

Previews select UTF-8-safe head/tail windows from original bytes after hooks, budget complete notices before choosing windows, and state the number of **original output bytes** omitted. Markers, notices and hook feedback are excluded from that count. Invalid source bytes are repaired for display while captures keep the original bytes. A long path uses a complete `metadata.spill_path` reference notice rather than a clipped path. Metadata meanings:

| Field | Meaning |
|---|---|
| `total_output_bytes` | Original command output bytes, or the non-shell tool's primary result bytes before display repair/annotations. |
| `omitted_output_bytes` | Original primary output bytes omitted from this displayed result. |
| `truncated` | True exactly when `omitted_output_bytes` is positive; capture warnings alone do not set it. |
| `spill_path` | Published only after capture creation and retention of data; may later expire through normal eviction. |
| `spill_bytes` | Retained prefix bytes, bounded by this snapshot's total. |
| `spill_truncated` | Capture failed to retain all bytes in this snapshot. Independent of preview truncation. |
| `capture_error` | Storage diagnostic; preserves actual command status and otherwise complete output. |
| `hook_feedback_truncated` | Hook annotation exceeded its separate display allowance. |

If capacity or storage fails, Codet keeps draining and preserves the real command status. Warnings use metadata and the diagnostic callback, without shortening a complete primary result or encouraging command replay. An omitted result includes a complete capture notice or an unavailable-capture notice. Compaction uses the same bounded UTF-8-safe selection, including its omission marker in the request budget; malformed provider JSON is still rejected.

Use read_file in every mode for referenced retained text. File contents stay verbatim through save/resume/fork even when they contain complete JSON objects. Provider adapters render page text followed by a compact <codet_result> metadata trailer instead of JSON-escaping the full page. Line offset/limit are one-based; optional byte_offset/byte_limit are zero-based and mutually exclusive with line paging. Responses include next_byte_offset for the original bytes actually returned, total_bytes and eof. Resume at that offset for partial long lines; incomplete UTF-8 sequences remain for the next page, while malformed bytes retain existing display repair. Reads stream through bounded buffers and never spill a duplicate of the source. File pages adapt to actual encoded output/context allowance; byte_limit requests default to 64 KiB with a 1 MiB maximum and may return less. Directories use one-based offset/limit entry pages, sorted names, next_entry_offset/eof and a 10,000-entry scan ceiling. Directory metadata includes scan_limited: true when a lookahead detects entries beyond that ceiling (before permission filtering). eof means the scanned subset has ended; truncated remains true for an incomplete listing even at eof. Every nonterminal page advances its cursor. Each request rescans; limited subsets have neither complete alphabetical coverage nor snapshot guarantees. Inspect specific files or subdirectories for omitted content. File storage does not grant shell authorization.

Search through exec_command requires its usual approval even for reads. Neither plan mode nor headless operation gains a search exemption. Use explicit exclusions with portable `find` and `grep`, rather than relying on GNU-specific recursive flags:

```sh
find . -type d \( -name .git -o -name build -o -name node_modules \) -prune -o \
  -type f -exec grep -I -n -E -e 'pattern with spaces|alternative' /dev/null {} +
```

`/dev/null` makes grep include file names even in a single-file batch; `-I` skips binary files on the supported host/Tiger grep subset. `-e` protects leading-hyphen patterns. For a literal pattern use `-F` instead of `-E`. Quote patterns and file names; never remove necessary quoting to bypass approval. Host integration checks exercise exclusions, binary handling and Unicode paths; Tiger verification of the system tools remains part of target acceptance. Without exclusions, shell grep requires explicit directory filtering.

apply_patch accepts LF/CRLF protocol lines throughout directives and hunks. Target files recognize LF and CRLF only: lone carriage returns remain content. Insertions use the first recognized newline, otherwise LF; untouched endings remain intact. Sequential first-match/fuzzy behavior remains intentional. User-facing session selection prefers an exact ID, then the newest matching name (row insertion order breaks timestamp ties). Ownership reloads, stored references and `--last` use exact IDs. Ambiguous/corrupt completed-tool records still fail load/export/resume/fork; raw diagnostic export is deferred.


Permission rules normalize lexical path components, including `..` after authored wildcard components, without expanding globs. Configured roots are literal across equivalent absolute aliases (including `/tmp` and `/private/tmp` on macOS), even when their names contain glob characters. Patch preflight and execution use the same LF/CRLF protocol parser, so denied patch paths are rejected before PreToolUse dispatch. In-memory rule sets are immutable snapshots replaced through configuration methods; parsed-rule caching uses snapshot identity. Directory inspection shares root/prefix canonicalization only within one listing and checks each returned entry. Root authorization and symlink checks remain in force; separate operations refresh filesystem-dependent checks.

Prompt expansion and hook/user additions are prepared before mutation. A bounded append transaction reserves space and moves only new messages, rolling back appended messages without allocation if insertion or persistence fails. Recovery therefore sees the original transcript on failed admission; existing conversation history is not duplicated for every prompt. apply_patch creates new files with LF; exact new-file CRLF bytes require an authorized shell command. Updates retain the target's existing recognized ending style.

Reviewed runtime corrections and contract changes are described in [CODEX-TOOLS.md](CODEX-TOOLS.md). They preserve captured prompt provenance and existing per-tool permissions. Host regressions include root `/` aliases, informed command/stdin approvals, durable completed-action failures, explicit pipe EOF, bounded cleanup refresh, provider schemas/images, late steering and display selection.

## Small-core Codex alignment

`/model` shows the current selection and, for the Codex provider, the bundled reference
catalog. `/model MODEL [EFFORT]` changes the current provider's selection between turns.
An explicit EFFORT pins the session selection. Omitted effort clears the pin and inherits configured
effort, using the known Codex model's captured default when no configured effort is set, or leaving
effort unspecified for other/unknown models. Known Codex effort combinations are validated before saving;
unknown model IDs remain valid. Catalog entries do not establish account availability.
No runtime catalog request is made. API fallback defaults are now `gpt-6.1-sol`,
`claude-sonnet-5-5` and `gemini-3.8-flash`; saved selections and explicit overrides take
precedence. The context default remains 65,536 tokens.

`/status` shows session identity, provider/model/effort, permissions and context limit.
`last_turn_usage_this_invocation` is null until a turn completes; it is not lifetime usage.
`/compact` uses the same budgeted compaction implementation as automatic compaction and
runs `PreCompact` with `trigger=manual`. It preserves the latest human message, its following
answer, protected tool outcomes and artifact references. Attachments after the last durable assistant
response remain attached until presented; this includes fresh human and tool images. A retired tool
image is carried as a user observation referencing the archived group, without orphan tool results.
Ambiguous image history is retained conservatively. A conversation with no older
history is a no-op. Cancellation, provider failure and failed persistence retain the prior
history. These commands report that they require an idle turn when entered during work;
they are never sent to the model as prompts.

Repeat `-i/--image PATH` for up to four initial attachments on fresh/resume/fork invocations.
Image-only input is valid. Relative paths are resolved from the invoking directory.
Attachments are consumed by the first submitted turn, use the existing high-detail encoder,
private artifact storage and combined 8 MiB request limit, and never authorize other files.
Explicit view_image deny rules remain effective. Missing/invalid/disabled images and unsupported efforts fail before
a new session/fork or selection update is published, keeping resume --last unchanged. Non-Apple builds retain their unavailable native-codec diagnostic.

Codex Responses preserves ordered assistant text items and optional `commentary`,
`partial_answer`, and `final_answer` phases. Streaming and completed item events share IDs.
Missing, null, nonstring and unknown phases are consistently untagged in both event paths;
the original provider replay remains unchanged.
Headless text/JSON results and `-o` contain the last nonempty assistant message rather than
concatenated progress. Progress appears once in the terminal or on headless stderr.
JSONL adds optional `phase` and `final_result` fields without changing existing required
fields; `final_result` prevents a terminal answer from also being printed as progress.
Other providers retain the single untagged-message path. Phases alone never force another
request. Tool batches, pending user input and response completion retain their existing
follow-up behavior. Full provider replay remains intact.

SQLite schema 7 retains nullable per-session reasoning effort and result references alongside ordered messages and provider conversation parts; schemas 1–6 migrate forward after a private backup and ownership checks.
Resume/fork keep explicitly saved effort for the same provider/model. Explicit CLI/profile effort wins;
a changed provider/model falls back to configured effort. Inherited defaults remain NULL in SQLite
and follow later configuration changes. Legacy empty saved values load as inherited; nonempty
legacy selections remain pinned because their provenance is unavailable. Agent turns and /new
preserve this distinction. Migrations acquire a write transaction and reread the schema version
before DDL; concurrent upgraders serialize and recheck, with all steps rolled back on database errors. Older messages without
`assistant_items` remain readable. Earlier binaries reject schema 7, so use the new binary
after migration. No credentials or configuration locations change.

See [reference fingerprints](validation/core-alignment-reference.json) and the
[compatibility ledger](FEATURE-PORT.md) for the selected upstream source snapshot.
The [PR #13 follow-up evidence](validation/pr13-followup.json) pins the recovery,
discovery, paging and phase fixes plus development-only Semgrep checks to their tested
source hashes. Tiger/HFS+ runtime and the 512 MB G4 acceptance remain owner-run.

The [checkpoint/context follow-up evidence](validation/checkpoint-context.json) records
pending-output recovery, normalized archive identity, exact wire sizing, resolved Semgrep
versions, and the mixed-history benchmark on the schema-6 main baseline.

See [reliability and provider modernization](RELIABILITY-MODERNIZATION.md) for schema 7, durability, raw error output, semantic compaction, API defaults and signed conversation epochs.

### Provider-state persistence

Known historical empty Anthropic assistant items normalize to empty wire arrays while retaining their source positions. Loads do not rewrite storage; the next owning save persists normalization. Other malformed derived caches require explicit repair. The full snapshot cache remains capped at 8 MiB. Large Anthropic epochs use an unchanged-prefix hint bound to a committed session revision and a per-session database token; ordinary appends serialize only the changed suffix and do not reread unchanged provider rows. Missing or stale hints fall back to full validation. Nested writes invalidate published state, and only a successful owning commit publishes a new cursor or snapshot. Full provider request serialization still scales with transmitted history.

Schema 7 adds `provider_revisions` and triggers for all provider-part mutations, including external
SQLite writes and moves between sessions. Unrelated session commits preserve prefix tickets;
changed session tokens force strict validation. Tokens are captured inside the owning transaction
and published after commit. Schema changes revalidate the revision table and triggers before reuse.
An indexed tail check rejects unexpected provider rows beyond the committed prefix.

Explicit recovery repair preserves unavailable original references in `recovery_unavailable` facts.
It replaces unusable active pointers with fresh relative archives marked as partial surviving
observations, retains journal records, and carries uncertainty through reconciliation, forks and
compaction. Newly created candidates are cleaned after failed publication; errors after backup
creation name that backup. No historical actions are replayed. Read-only repair inspection does
not rewrite session rows; opening an older database can still perform the normal schema migration.

Recovery archive decoding uses a bounded 8 MiB cache, rechecks private file identity on reuse, and
retries unavailable archives. Live process observations remain fresh. All request paths share
runtime-message construction and runtime-aware budgets. Provider decoding failures retain raw
frames and become provider errors, so optional compaction can safely report and skip them.

[PR #17 follow-up validation](validation/pr17-correctness-scaling.json) records schema-7 migration,
rollback, repair, replay and cache regressions alongside the offline validation matrix.

### Interactive slash input

Built-in commands keep precedence. Other identifier-shaped slash input expands
only when an eligible custom command exists in the trusted project or home command
search path. Missing names and paths such as `/tmp` or `/tmp/build.log` are ordinary
prose in interactive sessions; a mistyped custom name can therefore reach the
model. Headless command expansion remains strict.

An existing custom command is read and expanded once when Enter admits the line,
even if diagnostic output delays its presentation or the current turn is still
running. Later command-file edits or removal do not alter that submission, and
creating a command later cannot reinterpret submitted prose. Prompt hooks receive
the original slash input; persistence and provider requests receive its frozen
expansion. Unsafe or unreadable candidates report a local error for that line
without starting a provider turn or discarding other admitted input.
