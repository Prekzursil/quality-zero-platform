"""Test workflow contracts."""

from __future__ import absolute_import, division

import re
import unittest
from pathlib import Path

import yaml  # type: ignore[import-untyped]

ROOT = Path(__file__).resolve().parents[1]
MUTATION_TEMPLATE_REF = "@7268fee30f1cf796938d97fe460259f27386a8cd"


class WorkflowContractTests(unittest.TestCase):
    """Protect the platform's workflow wrapper and reusable contract invariants."""

    def test_reusable_mutation_workflows_do_not_reference_openai_api_key_lane(self) -> None:
        """Keep mutation workflows on Codex auth instead of deprecated OpenAI secret lanes."""
        workflow_paths = [
            ROOT / ".github" / "workflows" / "reusable-remediation-loop.yml",
            ROOT / ".github" / "workflows" / "reusable-backlog-sweep.yml",
        ]

        for path in workflow_paths:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("openai/codex-action", text, path.name)
            self.assertNotIn("OPENAI_API_KEY", text, path.name)
            self.assertIn("run_codex_exec.py", text, path.name)
            self.assertIn("CODEX_AUTH_JSON", text, path.name)
            self.assertIn("codex_runner_labels_json", text, path.name)

    def test_reusable_workflows_check_the_platform_out_at_their_own_commit(self) -> None:
        """A caller (or a PR head) can no longer pick the platform scripts a job runs.

        ``job.workflow_repository`` / ``job.workflow_sha`` name the reusable
        workflow file itself, so the scripts always match the workflow that
        drives them. ``platform_ref`` used to default to ``main``, which ran a
        caller pinned to an old workflow against the newest scripts.
        """
        for path in sorted((ROOT / ".github" / "workflows").glob("reusable-*.yml")):
            text = path.read_text(encoding="utf-8")
            with self.subTest(workflow=path.name):
                self.assertNotIn("inputs.platform_ref", text)
                self.assertNotIn("inputs.platform_repository", text)
                doc = yaml.safe_load(text)
                declared = (doc[True].get("workflow_call") or {}).get("inputs") or {}
                for name in ("platform_repository", "platform_ref"):
                    if name in declared:
                        self.assertIn("Deprecated and ignored", declared[name]["description"])
                for job in doc["jobs"].values():
                    for step in job.get("steps", []):
                        settings = step.get("with") or {}
                        # Every checkout naming a repository that is not the caller's
                        # target (``inputs.repo_slug``) is the platform itself.
                        if (
                            str(step.get("uses", "")).startswith("actions/checkout@")
                            and "repository" in settings
                            and "inputs.repo_slug" not in str(settings["repository"])
                        ):
                            self.assertEqual(settings["repository"], "${{ job.workflow_repository }}")
                            if settings.get("path") != "audit-store":
                                self.assertEqual(settings["ref"], "${{ job.workflow_sha }}")

    def test_codecov_skips_dependabot_prs_visibly_instead_of_failing(self) -> None:
        """A Dependabot PR has no CODECOV_TOKEN; a tokenless upload never lands, so the flag check failed them all."""
        doc = yaml.safe_load(
            (ROOT / ".github" / "workflows" / "reusable-codecov-analytics.yml").read_text(encoding="utf-8")
        )
        job = doc["jobs"]["codecov-analytics"]
        self.assertEqual(
            job["env"]["CODECOV_UPLOADABLE"],
            "${{ secrets.CODECOV_TOKEN != '' || github.event.pull_request.user.login != 'dependabot[bot]' }}",
        )
        steps = {step.get("name"): step for step in job["steps"]}
        self.assertEqual(
            steps["Upload coverage to Codecov (per-flag split)"]["if"], "${{ env.CODECOV_UPLOADABLE == 'true' }}"
        )
        self.assertEqual(steps["Validate Codecov flags"]["if"], "${{ always() && env.CODECOV_UPLOADABLE == 'true' }}")
        notice = steps["Codecov upload skipped (Dependabot PR, no token)"]
        self.assertEqual(notice["if"], "${{ env.CODECOV_UPLOADABLE != 'true' }}")
        self.assertIn("::notice title=Codecov upload skipped::", notice["run"])

    def test_a_reenabled_codex_workflow_fails_visibly_without_its_secret(self) -> None:
        """CODEX_AUTH_JSON is being removed: re-enabling either Codex workflow must fail first, by name."""
        for name, job in (
            ("quality-zero-backlog.yml", "shared-backlog-sweep"),
            ("quality-zero-remediation.yml", "shared-remediation-loop"),
        ):
            with self.subTest(workflow=name):
                workflow = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))
                guard = workflow["jobs"]["require-codex-auth"]
                self.assertEqual(guard["permissions"], {})
                self.assertEqual(guard["env"]["CODEX_AUTH_PRESENT"], "${{ secrets.CODEX_AUTH_JSON != '' }}")
                (step,) = guard["steps"]
                self.assertEqual(step["if"], "${{ env.CODEX_AUTH_PRESENT != 'true' }}")
                self.assertIn("::error title=CODEX_AUTH_JSON not configured::", step["run"])
                self.assertIn("exit 1", step["run"])
                self.assertEqual(workflow["jobs"][job]["needs"], "require-codex-auth")
                self.assertEqual(guard.get("if"), workflow["jobs"][job].get("if"))

    def test_an_opted_in_sonar_scan_without_its_token_says_it_was_skipped(self) -> None:
        """The scan is opt-in; opted in with no SONAR_TOKEN it must not vanish silently."""
        workflow = yaml.safe_load(
            (ROOT / ".github" / "workflows" / "reusable-scanner-matrix.yml").read_text(encoding="utf-8")
        )
        steps = workflow["jobs"]["scanner"]["steps"]
        names = [step.get("name", "") for step in steps]
        notice = steps[names.index("SonarCloud scan skipped (no SONAR_TOKEN)")]
        self.assertIn("env.SONAR_TOKEN_PRESENT != 'true'", notice["if"])
        self.assertIn("steps.profile.outputs.sonar_coverage_enabled == 'true'", notice["if"])
        self.assertIn("::warning title=SonarCloud scan skipped::", notice["run"])
        scan = steps[names.index("SonarCloud scan")]
        self.assertIn("env.SONAR_TOKEN_PRESENT == 'true'", scan["if"])

    def test_the_workflow_gate_lints_the_consumer_templates_too(self) -> None:
        """Governed repos copy templates/repo/.github/workflows: a defect there must fail QZP's own gate."""
        workflow = yaml.safe_load(
            (ROOT / ".github" / "workflows" / "quality-zero-platform.yml").read_text(encoding="utf-8")
        )
        steps = {step.get("name", ""): step for step in workflow["jobs"]["workflows"]["steps"]}
        actionlint = steps["gate-workflows actionlint"]["run"]
        self.assertIn("templates/repo/.github/workflows/*.y*ml", actionlint)
        self.assertIn('/tmp/actionlint -color "${workflows[@]}"', actionlint)
        zizmor = steps["gate-workflows zizmor"]["run"]
        self.assertIn("--format plain .github/workflows templates/repo/.github/workflows", zizmor)
        self.assertTrue(sorted((ROOT / "templates" / "repo" / ".github" / "workflows").glob("*.yml")))

    def test_every_own_commit_checkout_is_pinned_to_this_workflows_own_commit(self) -> None:
        """The invariant the dismissed own-commit false positives (#312-#317) rest on.

        The alert fingerprint covers only the step's first 100 non-space
        characters (name + comment), never ``repository:`` or ``ref:``. So if
        a step with this name ever checked out a ref a caller or a PR head
        could choose, CodeQL would raise the same fingerprint and the alert
        would stay dismissed. Hence, both ways round: a step with this name
        checks out exactly job.workflow_repository at job.workflow_sha,
        without persisted credentials and with no second ref, repository or
        name, and every checkout of job.workflow_sha carries this name.
        Expressions are compared without whitespace (``${{job.workflow_sha}}``
        is the same reference), and both workflow suffixes are scanned.
        """
        canonical = "Check out the platform at this workflow's own commit"
        own_ref, own_repo = "${{job.workflow_sha}}", "${{job.workflow_repository}}"

        def expr(value: object) -> str:
            return re.sub(r"\s+", "", str(value or ""))

        found = 0
        workflows = ROOT / ".github" / "workflows"
        for path in sorted([*workflows.glob("*.yml"), *workflows.glob("*.yaml")]):
            text = path.read_text(encoding="utf-8")
            workflow = yaml.safe_load(text)
            lines = text.split("\n")
            starts = [i for i, line in enumerate(lines) if line.strip() == f"- name: {canonical}"]
            structural = 0
            for job_id, job in (workflow.get("jobs") or {}).items():
                for step in job.get("steps") or []:
                    named = step.get("name") == canonical
                    with_ = step.get("with") or {}
                    if not (named or expr(with_.get("ref")) == own_ref):
                        continue
                    found += 1
                    structural += named
                    with self.subTest(workflow=path.name, job=job_id):
                        self.assertTrue(named, "a job.workflow_sha checkout must carry the canonical name")
                        self.assertTrue(str(step.get("uses", "")).startswith("actions/checkout@"))
                        self.assertEqual(expr(with_.get("repository")), own_repo)
                        self.assertEqual(expr(with_.get("ref")), own_ref)
                        self.assertIs(with_.get("persist-credentials"), False)
                        self.assertLessEqual(set(with_), {"repository", "ref", "path", "persist-credentials"})
            # Every step that READS as canonical must BE one: a later duplicate name: key would leave
            # the fingerprinted first line in place while YAML sees another step.
            with self.subTest(workflow=path.name, check="textual == structural canonical steps"):
                self.assertEqual(len(starts), structural)
            # YAML keeps only the last of two equal keys, so read each step's own lines too.
            for start in starts:
                indent = len(lines[start]) - len(lines[start].lstrip())
                block = []
                for line in lines[start + 1 :]:
                    if line.strip() and len(line) - len(line.lstrip()) <= indent:
                        break
                    block.append(line.strip())
                with self.subTest(workflow=path.name, line=start + 1):
                    refs = [expr(line[len("ref:") :]) for line in block if line.startswith("ref:")]
                    repos = [expr(line[len("repository:") :]) for line in block if line.startswith("repository:")]
                    self.assertEqual(refs, [own_ref])
                    self.assertEqual(repos, [own_repo])
                    self.assertEqual([line for line in block if line.startswith("name:")], [])
        self.assertGreaterEqual(found, 14)

    def test_a_pin_bump_cannot_re_identify_an_own_commit_checkout_alert(self) -> None:
        """CodeQL's alert fingerprint hashes the first 100 non-space/tab characters from the alert's first line.

        The own-commit platform checkouts carry dismissed false positives
        (CodeQL does not model job.workflow_sha). If that window reaches the
        pinned SHA, every Dependabot bump re-identifies them as new alerts
        (#306-#310). The comment line keeps the window inside name + comment.
        """
        name = "- name: Check out the platform at this workflow's own commit"
        found = 0
        for path in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
            lines = path.read_text(encoding="utf-8").split("\n")
            for start in [i for i, line in enumerate(lines) if line.strip() == name]:
                found += 1
                tail = "".join(ch for ch in "\n".join(lines[start:]) if ch not in " \t")
                with self.subTest(workflow=path.name, line=start + 1):
                    self.assertNotIn("@", tail[:100], "the fingerprint window reaches the action pin")
                    self.assertIn("uses:actions/checkout@", tail[:400])
        self.assertGreaterEqual(found, 14)

    def test_an_apply_run_without_drift_sync_pat_fails_visibly(self) -> None:
        """QZP has no DRIFT_SYNC_PAT: a non-dry wave computed everything and finished green having changed nothing."""
        for name, apply_step in (
            ("reusable-drift-sync.yml", "Apply drift fixes + open PR"),
            ("reusable-bump-workflow-shas.yml", "Open bump PR on consumer repo"),
            ("reusable-bump-apply.yml", "Commit + open bump PR on consumer repo"),
        ):
            with self.subTest(workflow=name):
                workflow = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))
                (job,) = workflow["jobs"].values()
                self.assertEqual(job["env"]["DRIFT_SYNC_PAT_PRESENT"], "${{ secrets.DRIFT_SYNC_PAT != '' }}")
                names = [step.get("name", "") for step in job["steps"]]
                guard = job["steps"][names.index("Fail when an apply runs without DRIFT_SYNC_PAT")]
                self.assertEqual(guard["if"], "${{ !inputs.dry_run && env.DRIFT_SYNC_PAT_PRESENT != 'true' }}")
                self.assertIn("::error title=DRIFT_SYNC_PAT not configured::", guard["run"])
                self.assertIn("exit 1", guard["run"])
                self.assertEqual(names.index(apply_step), names.index(guard["name"]) + 1)

    def test_no_step_gates_on_its_own_env(self) -> None:
        """A step's own env does not exist yet when its `if:` is evaluated.

        `if: env.X == 'true'` with X defined only in that step's `env:` is
        always false, so the step is skipped silently on every run. That
        is how the drift-sync and bump PR steps, the bypass audit commit
        and the SonarCloud scan never ran. Gate flags belong in the job
        or workflow env, which may read `secrets`.
        """
        env_ref = re.compile(r"\benv\.([A-Za-z_][A-Za-z0-9_]*)")
        for path in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
            doc = yaml.safe_load(path.read_text(encoding="utf-8"))
            outer = set(doc.get("env") or {})
            for job_name, job in (doc.get("jobs") or {}).items():
                visible = outer | set(job.get("env") or {})
                for step in job.get("steps") or []:
                    own_only = {
                        name
                        for name in env_ref.findall(str(step.get("if", "")))
                        if name in (step.get("env") or {}) and name not in visible
                    }
                    with self.subTest(workflow=path.name, job=job_name, step=step.get("name") or step.get("uses")):
                        self.assertEqual(own_only, set())

    def test_actionlint_ignores_only_the_job_workflow_properties(self) -> None:
        """The one actionlint exception is the job context's workflow_* fields, nothing broader."""
        config = yaml.safe_load((ROOT / ".github" / "actionlint.yaml").read_text(encoding="utf-8"))
        (rules,) = config["paths"].values()
        self.assertEqual(
            rules["ignore"],
            [
                (
                    'property "workflow_(sha|repository|ref|file_path)" is not defined in object type '
                    r"\{check_run_id: number; container:"
                )
            ],
        )

    def test_self_wrapper_workflows_do_not_inherit_all_secrets(self) -> None:
        """Ensure top-level wrappers pass only the secrets they actually need."""
        workflow_paths = [
            ROOT / ".github" / "workflows" / "quality-zero-platform.yml",
            ROOT / ".github" / "workflows" / "quality-zero-gate.yml",
            ROOT / ".github" / "workflows" / "codecov-analytics.yml",
            ROOT / ".github" / "workflows" / "codeql.yml",
            ROOT / ".github" / "workflows" / "quality-zero-remediation.yml",
            ROOT / ".github" / "workflows" / "quality-zero-backlog.yml",
        ]

        for path in workflow_paths:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("secrets: inherit", text, path.name)
            # quality-zero-platform.yml migrated to the LEAN self-gate (ruff +
            # opengrep + charter, see the workflow header) and no longer forwards
            # ``platform_repository`` to the scanner-matrix. quality-zero-gate.yml
            # still calls the shared reusable-quality-zero-gate and keeps it.
            if path.name == "quality-zero-gate.yml":
                self.assertIn("platform_repository: ${{ github.repository }}", text, path.name)
            if path.name == "codeql.yml":
                self.assertIn("uses: ./.github/workflows/reusable-codeql.yml", text, path.name)
                self.assertIn("merge_group:", text, path.name)
                self.assertIn("security-events: write", text, path.name)

    def test_repo_template_parity_wrappers_pin_controller_release_and_do_not_inherit_all_secrets(self) -> None:
        """Keep repo templates pinned to the controller release with explicit secrets only."""
        workflow_paths = [
            ROOT / "templates" / "repo" / ".github" / "workflows" / "quality-zero-platform.yml",
            ROOT / "templates" / "repo" / ".github" / "workflows" / "quality-zero-gate.yml",
            ROOT / "templates" / "repo" / ".github" / "workflows" / "codecov-analytics.yml",
            ROOT / "templates" / "repo" / ".github" / "workflows" / "codeql.yml",
        ]

        for path in workflow_paths:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("secrets: inherit", text, path.name)
            self.assertIn("@d7a94db4ab57df42940832cf67b730c673af7da6", text, path.name)
            self.assertIn("platform_repository: Prekzursil/quality-zero-platform", text, path.name)
            self.assertIn("platform_ref: main", text, path.name)
            self.assertIn("merge_group:", text, path.name)
            self.assertIn("checks_requested", text, path.name)

    def test_repo_template_parity_wrappers_set_explicit_top_level_permissions(self) -> None:
        """Require the published repo templates to declare explicit wrapper permissions."""
        workflow_expectations = {
            "quality-zero-platform.yml": [
                "permissions:",
                "  contents: read",
                "  id-token: write",
                "  pull-requests: write",
                "      pull-requests: write",
            ],
            "quality-zero-gate.yml": [
                "permissions:",
                "  contents: read",
            ],
            "codecov-analytics.yml": [
                "permissions:",
                "  contents: read",
                "  id-token: write",
            ],
            "codeql.yml": [
                "permissions:",
                "  actions: read",
                "  contents: read",
                "  security-events: write",
            ],
        }

        for name, expected_lines in workflow_expectations.items():
            text = (ROOT / "templates" / "repo" / ".github" / "workflows" / name).read_text(encoding="utf-8")
            for expected in expected_lines:
                self.assertIn(expected, text, name)

    def test_repo_template_mutation_wrappers_pin_controller_and_pass_only_required_inputs_and_secrets(self) -> None:
        """Verify mutation templates stay pinned and expose only trusted inputs and secrets."""
        workflow_expectations = {
            "quality-zero-backlog.yml": [
                MUTATION_TEMPLATE_REF,
                "permissions:",
                "  contents: write",
                "  pull-requests: write",
                "workflow_dispatch:",
                "lane: quality",
                "CODEX_AUTH_JSON: ${{ secrets.CODEX_AUTH_JSON }}",
            ],
            "quality-zero-remediation.yml": [
                MUTATION_TEMPLATE_REF,
                "permissions:",
                "  contents: write",
                "  pull-requests: write",
                "workflow_dispatch:",
                "failure_context: Quality Zero Gate",
                "CODEX_AUTH_JSON: ${{ secrets.CODEX_AUTH_JSON }}",
                "workflow_run: # zizmor: ignore[dangerous-triggers]",
            ],
        }

        for name, expected_lines in workflow_expectations.items():
            text = (ROOT / "templates" / "repo" / ".github" / "workflows" / name).read_text(encoding="utf-8")
            self.assertNotIn("secrets: inherit", text, name)
            self.assertNotIn("workflow_dispatch:\n    inputs:", text, name)
            self.assertNotIn("inputs.tool", text, name)
            self.assertNotIn("inputs.failure_context", text, name)
            for expected in expected_lines:
                self.assertIn(expected, text, name)

    def test_self_remediation_wrapper_documents_trusted_workflow_run_trigger(self) -> None:
        """Document the trusted workflow_run trigger for the self-remediation wrapper."""
        text = (ROOT / ".github" / "workflows" / "quality-zero-remediation.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_run: # zizmor: ignore[dangerous-triggers]", text)

    def test_self_wrapper_workflows_use_current_ref_for_platform_checkout(self) -> None:
        """Check self-hosted wrappers out at the current controller ref for the running event."""
        # quality-zero-platform.yml is intentionally absent: the lean self-gate
        # checks out at the default ref (no platform_ref indirection needed).
        workflow_expectations = {
            "quality-zero-gate.yml": "platform_ref: ${{ github.event.pull_request.head.sha || github.sha }}",
            "codecov-analytics.yml": "platform_ref: ${{ github.event.pull_request.head.sha || github.sha }}",
            "codeql.yml": "platform_ref: ${{ github.event.pull_request.head.sha || github.sha }}",
            "quality-zero-remediation.yml": "platform_ref: ${{ github.event.workflow_run.head_sha || github.sha }}",
            "quality-zero-backlog.yml": "platform_ref: ${{ github.sha }}",
        }

        for name, expected in workflow_expectations.items():
            text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
            self.assertIn(expected, text, name)

    def test_wrapper_triplets_support_merge_group(self) -> None:
        """Ensure merge queue events receive the required wrapper statuses."""
        workflow_paths = [
            ROOT / ".github" / "workflows" / "quality-zero-platform.yml",
            ROOT / ".github" / "workflows" / "quality-zero-gate.yml",
            ROOT / ".github" / "workflows" / "codecov-analytics.yml",
            ROOT / ".github" / "workflows" / "codeql.yml",
            ROOT / "templates" / "repo" / ".github" / "workflows" / "quality-zero-platform.yml",
            ROOT / "templates" / "repo" / ".github" / "workflows" / "quality-zero-gate.yml",
            ROOT / "templates" / "repo" / ".github" / "workflows" / "codecov-analytics.yml",
            ROOT / "templates" / "repo" / ".github" / "workflows" / "codeql.yml",
        ]

        for path in workflow_paths:
            text = path.read_text(encoding="utf-8")
            self.assertIn("merge_group:", text, path.name)
            self.assertIn("checks_requested", text, path.name)

    def test_manual_wrapper_dispatches_do_not_expose_user_supplied_inputs(self) -> None:
        """Keep manual mutation wrappers free of attacker-controlled workflow_dispatch inputs."""
        workflow_paths = [
            ROOT / ".github" / "workflows" / "quality-zero-remediation.yml",
            ROOT / ".github" / "workflows" / "quality-zero-backlog.yml",
        ]

        for path in workflow_paths:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("workflow_dispatch:\n    inputs:", text, path.name)

    def test_mutation_workflows_sanitize_user_controlled_inputs_in_run_blocks(self) -> None:
        """Reject direct interpolation of untrusted workflow inputs inside shell commands."""
        workflow_paths = [
            ROOT / ".github" / "workflows" / "reusable-remediation-loop.yml",
            ROOT / ".github" / "workflows" / "reusable-backlog-sweep.yml",
        ]

        forbidden_snippets = [
            "${{ inputs.repo_slug }}",
            "${{ inputs.failure_context }}",
            "${{ inputs.lane }}",
            "${{ inputs.sha || github.sha }}",
        ]

        for path in workflow_paths:
            text = path.read_text(encoding="utf-8")
            for snippet in forbidden_snippets:
                self.assertNotIn(f'--repo-slug "{snippet}"', text, path.name)
                self.assertNotIn(f'--failure-context "{snippet}"', text, path.name)
                self.assertNotIn(f'--artifact "Target SHA: {snippet}"', text, path.name)

    def test_scanner_matrix_pins_qlty_actions_to_full_sha(self) -> None:
        """Pin QLTY and PR creation actions to immutable full SHAs."""
        text = (ROOT / ".github" / "workflows" / "reusable-scanner-matrix.yml").read_text(encoding="utf-8")
        # v2.8.0 (upstream tag v2.8.0^{} resolves to this commit)
        self.assertIn("qltysh/qlty-action/install@a46e29cfd54065ae8a2c6b1fd3446aed1b1a4257", text)
        self.assertIn(
            "matrix.lane == 'qlty_zero' || (matrix.lane == 'coverage' && steps.profile.outputs.qlty_coverage_files != '' && runner.os != 'Windows')",
            text,
        )
        self.assertIn('qlty_executable = shutil.which("qlty")', text)
        self.assertIn("normalize_coverage_for_qlty.py", text)
        self.assertIn("subprocess.run(command, executable=qlty_executable, check=True)", text)
        self.assertIn("job_name: QLTY Zero", text)
        self.assertIn("lane: qlty_zero", text)
        self.assertIn("run_qlty_zero.py", text)
        self.assertIn("job_name: DeepSource Visible Zero", text)
        self.assertIn("lane: deepsource_visible", text)
        self.assertIn("check_deepsource_zero.py", text)
        self.assertIn("dtolnay/rust-toolchain@631a55b12751854ce901bb631d5902ceb48146f7", text)

        backlog_text = (ROOT / ".github" / "workflows" / "reusable-backlog-sweep.yml").read_text(encoding="utf-8")
        remediation_text = (ROOT / ".github" / "workflows" / "reusable-remediation-loop.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("peter-evans/create-pull-request@3ffccacd46053766916f087ce41d627c0b8cf2d1", backlog_text)
        self.assertIn("peter-evans/create-pull-request@3ffccacd46053766916f087ce41d627c0b8cf2d1", remediation_text)

    def test_scanner_matrix_pins_codecov_upload_and_keeps_token_optional(self) -> None:
        """Codecov upload removed from scanner-matrix per §7.3 — kept in reusable-codecov-analytics.yml only."""
        text = (ROOT / ".github" / "workflows" / "reusable-scanner-matrix.yml").read_text(encoding="utf-8")
        # Scanner-matrix still declares the token secret (forwarded to lane runtime)
        self.assertIn("CODECOV_TOKEN:", text)
        self.assertIn("required: false", text)
        # Codecov upload action must NOT be in scanner-matrix (removed per §7.3)
        self.assertNotIn("codecov/codecov-action@", text)

        # NOTE: quality-zero-platform.yml no longer forwards CODECOV_TOKEN — it
        # migrated to the lean self-gate (ruff + opengrep + charter) and does not
        # run Codecov. The token contract is still asserted on the dedicated
        # codecov-analytics.yml wrapper + reusable below (fleet path unchanged).
        analytics_text = (ROOT / ".github" / "workflows" / "codecov-analytics.yml").read_text(encoding="utf-8")
        self.assertIn("CODECOV_TOKEN: ${{ secrets.CODECOV_TOKEN }}", analytics_text)

        reusable_text = (ROOT / ".github" / "workflows" / "reusable-codecov-analytics.yml").read_text(encoding="utf-8")
        self.assertIn("required: false", reusable_text)
        # Phase 2 of docs/QZP-V2-DESIGN.md swaps the single codecov-action
        # upload for a per-flag loop via the Codecov CLI, so the pinned
        # action SHA and its ``files:`` / ``use_oidc:`` inputs are gone.
        # The ``coverage_inputs_json`` loop + the post-upload
        # ``validate_codecov_flags.py`` validator replace them.
        self.assertNotIn("codecov/codecov-action@", reusable_text)
        self.assertIn("CODECOV_TOKEN: ${{ secrets.CODECOV_TOKEN }}", reusable_text)
        self.assertIn(
            "COVERAGE_INPUTS_JSON: ${{ steps.profile.outputs.coverage_inputs_json }}",
            reusable_text,
        )
        self.assertIn("https://cli.codecov.io/latest/linux/codecov", reusable_text)
        self.assertIn("upload-process", reusable_text)
        self.assertIn("validate_codecov_flags.py", reusable_text)
        self.assertEqual(reusable_text.count("persist-credentials: false"), 2)
        self.assertIn('profile_path = Path(os.environ["RUNNER_TEMP"]) / "profile.json"', reusable_text)
        self.assertIn(
            'coverage = json.loads(profile_path.read_text(encoding="utf-8")).get("coverage", {})', reusable_text
        )

    def test_scanner_matrix_exports_provider_credentials_to_lane_runtime(self) -> None:
        """Expose the provider credentials and repo metadata required by scanner lanes."""
        text = (ROOT / ".github" / "workflows" / "reusable-scanner-matrix.yml").read_text(encoding="utf-8")
        for expected in [
            "SONAR_TOKEN: ${{ secrets.SONAR_TOKEN }}",
            "CODACY_API_TOKEN: ${{ secrets.CODACY_API_TOKEN }}",
            "SENTRY_AUTH_TOKEN: ${{ secrets.SENTRY_AUTH_TOKEN }}",
            "GITHUB_TOKEN: ${{ github.token }}",
            "REPO_SLUG: ${{ inputs.repo_slug }}",
            "TARGET_SHA: ${{ inputs.sha != '' && inputs.sha || github.sha }}",
            "BRANCH_NAME: ${{ inputs.branch_name != '' && inputs.branch_name || github.head_ref || github.ref_name }}",
            "PULL_REQUEST_NUMBER: ${{ inputs.pull_request_number }}",
            "SENTRY_ORG: ${{ vars.SENTRY_ORG }}",
            "SENTRY_PROJECT: ${{ vars.SENTRY_PROJECT }}",
        ]:
            self.assertIn(expected, text)
        self.assertIn("PULL_REQUEST_AUTHOR: ${{ inputs.pull_request_author }}", text)
        self.assertIn(
            "PULL_REQUEST_HEAD_REF: ${{ inputs.pull_request_head_ref != '' && inputs.pull_request_head_ref || github.head_ref || '' }}",
            text,
        )

    def test_scanner_matrix_checks_out_the_triggering_commit_never_a_caller_ref(self) -> None:
        """CodeQL alert #303: no caller-chosen ref, and a fork's code never reaches a self-hosted runner."""
        workflow = yaml.safe_load(
            (ROOT / ".github" / "workflows" / "reusable-scanner-matrix.yml").read_text(encoding="utf-8")
        )
        steps = workflow["jobs"]["scanner"]["steps"]
        names = [step.get("name", "") for step in steps]
        checkout = steps[names.index("Check out the code under test")]
        self.assertEqual(checkout["with"], {"path": "repo", "persist-credentials": False})
        guard = steps[names.index("Refuse a fork's code on a self-hosted runner")]
        self.assertEqual(names.index(guard["name"]), 0)
        for clause in (
            "github.event_name == 'pull_request'",
            "github.event.pull_request.head.repo.full_name != github.repository",
            "runner.environment == 'self-hosted'",
        ):
            self.assertIn(clause, guard["if"])
        self.assertIn("exit 1", guard["run"])
        text = (ROOT / ".github" / "workflows" / "reusable-scanner-matrix.yml").read_text(encoding="utf-8")
        self.assertNotIn("ref: ${{ inputs.sha", text)
        self.assertEqual(text.count("persist-credentials: false"), 3)

    def test_scanner_matrix_uses_configurable_runner_for_coverage_lane(self) -> None:
        """Allow the coverage lane to select its dedicated runner configuration."""
        text = (ROOT / ".github" / "workflows" / "reusable-scanner-matrix.yml").read_text(encoding="utf-8")
        self.assertIn("matrix.lane == 'coverage'", text)
        self.assertIn("coverage_runner", text)
        self.assertIn("windows-latest", text)

    def test_scanner_matrix_scopes_sonar_and_codacy_zero_to_the_current_pull_request(self) -> None:
        """Scope PR-aware scanners to the current PR metadata when that context exists."""
        text = (ROOT / ".github" / "workflows" / "reusable-scanner-matrix.yml").read_text(encoding="utf-8")
        self.assertIn('pull_request_number = os.environ.get("PULL_REQUEST_NUMBER", "").strip()', text)
        self.assertIn('branch_name = os.environ.get("BRANCH_NAME", "").strip()', text)
        self.assertIn("if pull_request_number:", text)
        self.assertIn('cmd.extend(["--pull-request", pull_request_number])', text)
        self.assertIn('cmd.extend(["--branch", branch_name])', text)
        self.assertNotIn('if pull_request_number and pr_issue_behavior == "introduced_only":', text)
        # The self-wrapper (quality-zero-platform.yml) no longer feeds PR metadata
        # to the scanner-matrix — it migrated to the lean self-gate. The PR-metadata
        # wiring is still required on the fleet TEMPLATE below (governed repos keep
        # the scanner-matrix contract, so their template still passes it through).
        template_text = (ROOT / "templates" / "repo" / ".github" / "workflows" / "quality-zero-platform.yml").read_text(
            encoding="utf-8"
        )
        for expected in [
            "branch_name: ${{ github.head_ref || github.ref_name }}",
            "pull_request_number: ${{ github.event.pull_request.number || '' }}",
            "pull_request_author: ${{ github.event.pull_request.user.login || '' }}",
            "pull_request_head_ref: ${{ github.event.pull_request.head.ref || github.head_ref || '' }}",
        ]:
            self.assertIn(expected, template_text)

    def test_semgrep_lane_hard_blocks_via_sarif_zero_gate(self) -> None:
        """Semgrep lane must hard-block on any finding via the SARIF zero gate.

        ``semgrep ci`` exits 0 when findings are tagged non-blocking on
        Semgrep Cloud — the gate would silently pass while findings sit on
        the dashboard. The lane writes SARIF and runs the zero-finding gate
        which counts ALL findings (blocking + non-blocking) and fails the
        lane when the count is non-zero. ``semgrep ci`` also refuses to
        run without ``SEMGREP_APP_TOKEN``, so the lane falls back to
        ``semgrep scan --config auto`` to keep producing SARIF without
        auth. This contract locks in the SARIF gate + fallback so a
        future refactor can't reintroduce the silent-pass / no-SARIF forms.
        """
        text = (ROOT / ".github" / "workflows" / "reusable-scanner-matrix.yml").read_text(encoding="utf-8")
        self.assertIn('"semgrep", "ci", "--sarif-output", str(sarif_path)', text)
        # The unauthenticated fallback must use ``semgrep scan --config auto``
        # so the SARIF still gets produced when SEMGREP_APP_TOKEN is unset.
        self.assertIn('"semgrep", "scan"', text)
        self.assertIn('"--config", "auto"', text)
        self.assertIn('"scripts/quality/check_semgrep_zero.py"', text)
        # Reject the silent-pass invocation: bare ``semgrep ci`` without
        # SARIF capture, and the broken ``--error`` form (not a valid
        # ``semgrep ci`` flag — ``ci`` rejects it as ``unknown option``).
        self.assertNotIn('run(["semgrep", "ci"], cwd=repo_dir)', text)
        self.assertNotIn('run(["semgrep", "ci", "--error"', text)

    def test_reusable_workflows_do_not_inline_inputs_inside_run_blocks(self) -> None:
        """Reject direct GitHub expression interpolation inside reusable workflow shell blocks."""
        workflow_expectations = {
            "reusable-codecov-analytics.yml": [
                '--repo-slug "${{ inputs.repo_slug }}"',
                '--event-name "${{ inputs.event_name }}"',
            ],
            "reusable-quality-zero-gate.yml": [
                '--repo-slug "${{ inputs.repo_slug }}"',
                '--event-name "${{ inputs.event_name }}"',
            ],
            "reusable-ruleset-sync.yml": [
                '--repo-slug "${{ inputs.repo_slug }}"',
                'f"repos/${{ inputs.repo_slug }}/rulesets"',
                'Path("${{ runner.temp }}/generated")',
            ],
            "reusable-scanner-matrix.yml": [
                '--repo-slug "${{ inputs.repo_slug }}"',
                '--event-name "${{ inputs.event_name }}"',
                '--repo "${{ inputs.repo_slug }}"',
                '--pull-request "${{ inputs.pull_request_number }}"',
            ],
        }

        for name, forbidden_snippets in workflow_expectations.items():
            text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
            for snippet in forbidden_snippets:
                self.assertNotIn(snippet, text, f"{name}: {snippet}")

    def test_quality_zero_gate_exports_github_token_to_required_check_probe(self) -> None:
        """Provide the GitHub token to the required-check probe without inline Python blocks."""
        text = (ROOT / ".github" / "workflows" / "reusable-quality-zero-gate.yml").read_text(encoding="utf-8")
        self.assertIn("GITHUB_TOKEN: ${{ github.token }}", text)
        self.assertIn("run_quality_zero_gate.py", text)
        self.assertNotIn("python - <<'PY'", text)

    def test_every_action_reference_is_pinned_to_a_commit(self) -> None:
        """A tag can be moved under every caller; a commit SHA cannot (zizmor's unpinned-uses)."""
        uses = re.compile(r"^\s*(?:-\s+)?uses:\s+(\S+)", re.MULTILINE)
        for path in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
            for ref in uses.findall(path.read_text(encoding="utf-8")):
                if ref.startswith("./"):
                    continue
                with self.subTest(workflow=path.name, ref=ref):
                    self.assertRegex(ref, r"@[0-9a-f]{40}$")

    def test_all_flagged_checkout_steps_disable_persisted_credentials(self) -> None:
        """Require every checkout step in the flagged workflows to disable persisted credentials.

        Steps are read from the parsed YAML, so a checkout pinned to a commit
        SHA is held to the contract exactly like one pinned to a tag.
        """
        workflow_paths = [
            ROOT / ".github" / "workflows" / "reusable-backlog-sweep.yml",
            ROOT / ".github" / "workflows" / "reusable-remediation-loop.yml",
            ROOT / ".github" / "workflows" / "reusable-quality-zero-gate.yml",
            ROOT / ".github" / "workflows" / "reusable-ruleset-sync.yml",
            ROOT / ".github" / "workflows" / "verify.yml",
        ]

        for path in workflow_paths:
            document = yaml.safe_load(path.read_text(encoding="utf-8"))
            checkouts = [
                step
                for job in (document.get("jobs") or {}).values()
                for step in job.get("steps") or []
                if str(step.get("uses", "")).startswith("actions/checkout@")
            ]
            with self.subTest(workflow=path.name):
                self.assertTrue(checkouts, f"{path.name} has no checkout step to check")
                for step in checkouts:
                    self.assertIs((step.get("with") or {}).get("persist-credentials"), False, path.name)

    def test_mutation_workflows_use_env_indirection_for_codex_auth_file(self) -> None:
        """Route Codex auth file paths through environment variables instead of inline expressions."""
        workflow_paths = [
            ROOT / ".github" / "workflows" / "reusable-backlog-sweep.yml",
            ROOT / ".github" / "workflows" / "reusable-remediation-loop.yml",
        ]

        for path in workflow_paths:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn('--auth-file "${{ needs.resolve-profile.outputs.codex_auth_file }}"', text, path.name)
            self.assertIn("CODEX_AUTH_FILE: ${{ needs.resolve-profile.outputs.codex_auth_file }}", text, path.name)
            self.assertIn('--auth-file "$CODEX_AUTH_FILE"', text, path.name)

    def test_parity_wrappers_list_push_pull_request_and_manual_triggers(self) -> None:
        """Keep self wrappers and published templates aligned on their trigger surfaces."""
        workflow_paths = [
            ROOT / ".github" / "workflows" / "quality-zero-platform.yml",
            ROOT / ".github" / "workflows" / "quality-zero-gate.yml",
            ROOT / ".github" / "workflows" / "codecov-analytics.yml",
            ROOT / "templates" / "repo" / ".github" / "workflows" / "quality-zero-platform.yml",
            ROOT / "templates" / "repo" / ".github" / "workflows" / "quality-zero-gate.yml",
            ROOT / "templates" / "repo" / ".github" / "workflows" / "codecov-analytics.yml",
        ]

        for path in workflow_paths:
            text = path.read_text(encoding="utf-8")
            self.assertIn("push:", text, path.name)
            self.assertIn("pull_request:", text, path.name)
            self.assertIn("workflow_dispatch:", text, path.name)
            self.assertIn("branches: [main, master]", text, path.name)

    def test_scanner_matrix_builds_quality_rollup_and_posts_sticky_pr_comment(self) -> None:
        """Preserve the quality rollup artifact and sticky PR comment publishing steps."""
        text = (ROOT / ".github" / "workflows" / "reusable-scanner-matrix.yml").read_text(encoding="utf-8")
        self.assertIn("quality-rollup", text)
        self.assertIn("build_quality_rollup.py", text)
        self.assertIn("post_pr_quality_comment.py", text)
        self.assertRegex(text, r"uses: actions/download-artifact@[0-9a-f]{40} # v\d+\.\d+\.\d+")
        self.assertIn("job_name: Dependency Alerts", text)
        self.assertIn('lane == "deps"', text)
        self.assertIn("check_dependabot_alerts.py", text)

    def test_the_drift_page_reads_live_drift_prs_before_rendering(self) -> None:
        """drift.html used to claim "Fleet is in sync" from a file no job wrote."""
        workflow = yaml.safe_load(
            (ROOT / ".github" / "workflows" / "publish-admin-dashboard.yml").read_text(encoding="utf-8")
        )
        names = [step.get("name", "") for step in workflow["jobs"]["build"]["steps"]]
        read = names.index("Read live drift-sync PRs")
        self.assertLess(read, names.index("Build Phase 5 dashboard pages (coverage / drift / audit)"))
        step = workflow["jobs"]["build"]["steps"][read]
        self.assertIn("scripts/quality/fleet_state.py", step["run"])
        self.assertIn("--drift-jsonl audit/drift-sync.jsonl", step["run"])
        self.assertEqual(step["env"]["GH_TOKEN"], "${{ github.token }}")

    def test_admin_dashboard_and_control_plane_admin_workflows_exist_with_expected_triggers(self) -> None:
        """Assert the admin dashboard and control-plane admin workflows keep their expected controls."""
        dashboard_text = (ROOT / ".github" / "workflows" / "publish-admin-dashboard.yml").read_text(encoding="utf-8")
        self.assertIn("schedule:", dashboard_text)
        self.assertIn("workflow_dispatch:", dashboard_text)
        self.assertIn("pages: write", dashboard_text)
        self.assertIn("id-token: write", dashboard_text)
        self.assertIn("build:", dashboard_text)
        self.assertIn("deploy:", dashboard_text)
        self.assertIn("permissions:", dashboard_text)
        self.assertIn("build_admin_dashboard.py", dashboard_text)
        self.assertIn("docs/admin", dashboard_text)
        self.assertIn("enablement: true", dashboard_text)

        admin_text = (ROOT / ".github" / "workflows" / "control-plane-admin.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", admin_text)
        self.assertIn("repo_slug:", admin_text)
        self.assertIn("operation:", admin_text)
        self.assertIn("control_plane_admin.py", admin_text)
        self.assertIn("create-pull-request", admin_text)
        self.assertIn("set-required-context", admin_text)
        self.assertIn("baseline_ref", admin_text)
        self.assertIn('options: ["enforce", "evidence_only", "non_regression"]', admin_text)
        self.assertIn("ADMIN_OPERATION: ${{ inputs.operation }}", admin_text)
        self.assertIn("ADMIN_REPO_SLUG: ${{ inputs.repo_slug }}", admin_text)
        self.assertIn('--repo-slug "$ADMIN_REPO_SLUG"', admin_text)
        self.assertNotIn('--repo-slug "${{ inputs.repo_slug }}"', admin_text)

    def test_coverage_publish_steps_have_no_silent_pass_mechanisms(self) -> None:
        """Lock in the strict-zero contract for coverage publishes.

        After PR #223, the Codacy + DeepSource publish steps no longer use
        ``continue-on-error: true`` or ``|| true`` to swallow upload
        failures. These were the silent-pass shapes that left fleet repos
        showing "no coverage" on cloud dashboards while the workflow
        reported green. Lock the contract so a future refactor can't
        reintroduce either pattern in the publish steps.
        """
        text = (ROOT / ".github" / "workflows" / "reusable-scanner-matrix.yml").read_text(encoding="utf-8")
        # The Codacy publish step must not silently swallow failures via
        # the action's continue-on-error attribute.
        codacy_block_start = text.find("Publish Codacy coverage")
        self.assertNotEqual(codacy_block_start, -1, "Publish Codacy coverage step is missing")
        codacy_block_end = text.find("Publish DeepSource coverage", codacy_block_start)
        codacy_block = text[codacy_block_start:codacy_block_end]
        # Match the directive at YAML-key level (leading whitespace +
        # bare key:value), not a reference inside a comment.
        import re as _re

        directive_match = _re.search(
            r"^\s+continue-on-error:\s*true\s*$",
            codacy_block,
            _re.MULTILINE,
        )
        self.assertIsNone(
            directive_match,
            "Codacy publish step must not silently swallow failures via continue-on-error",
        )
        # The Codacy publish step must run the reporter in account-token mode
        # by wiring the already-valid ``CODACY_API_TOKEN`` via ``api-token``
        # (the project-scoped ``CODACY_PROJECT_TOKEN`` was never provisioned,
        # so a project-token-only step uploaded with an empty token and the
        # Coverage 100 Gate stayed red).
        self.assertIn(
            "api-token: ${{ secrets.CODACY_API_TOKEN }}",
            codacy_block,
            "Codacy publish step must wire api-token from CODACY_API_TOKEN",
        )
        self.assertIn(
            "project-token: ${{ secrets.CODACY_PROJECT_TOKEN }}",
            codacy_block,
            "Codacy publish step must keep project-token for project-token mode",
        )
        # The DeepSource publish step must propagate per-file ``deepsource
        # report`` exit codes — ``|| true`` was the previous silent-pass.
        deepsource_block_start = text.find("Publish DeepSource coverage")
        self.assertNotEqual(deepsource_block_start, -1, "Publish DeepSource coverage step is missing")
        # Look for the next step boundary or end of step list.
        deepsource_block_end = text.find("- name:", deepsource_block_start + 1)
        deepsource_block = text[deepsource_block_start:deepsource_block_end]
        # Reject ``|| true`` on the per-file report invocations specifically.
        self.assertNotIn(
            'deepsource report --analyzer test-coverage --key python --value-file "$f" || true',
            deepsource_block,
            "DeepSource Python coverage report must not be ||true-suppressed",
        )
        self.assertNotIn(
            'deepsource report --analyzer test-coverage --key javascript --value-file "$f" || true',
            deepsource_block,
            "DeepSource JavaScript coverage report must not be ||true-suppressed",
        )
        # Both steps should fail loud when their respective secrets are
        # missing — preflight checks emit ``::error::`` and exit 1. The
        # Codacy preflight message is only required on the script-based
        # step path; the action-based path has no shell preflight.
        if "set -euo pipefail" in codacy_block:
            self.assertIn(
                "CODACY_PROJECT_TOKEN secret is missing",
                text,
                "Workflow must emit an actionable error when CODACY_PROJECT_TOKEN is missing",
            )
        self.assertIn(
            "DEEPSOURCE_DSN secret is missing",
            text,
            "Workflow must emit an actionable error when DEEPSOURCE_DSN is missing",
        )


class Gate4SastScanSetTests(unittest.TestCase):
    """Gate 4 must scan a DELIBERATE file set, not one inherited from a vendor default.

    Measured 2026-08-11 on the pinned CI engine (opengrep v1.22.0 CLI, Linux --
    the exact build ``reusable-quality.yml`` installs) with a controlled
    detector, one variable changed at a time:

    * A byte-identical vulnerable Go file FIRES under ``src/`` and is INVISIBLE
      under ``tests/``. ``paths.scanned`` listed 3 of 4 files and
      ``paths.skipped`` reported ``none`` -- nothing in the output says the test
      tree was dropped.
    * Pointing the scanner *directly* at ``tests/`` returns
      ``paths.scanned: []``, so an explicit path argument does NOT override it.
    * The engine drops the built-in ignore template as soon as ANY
      ``.semgrepignore`` exists in the scanned root -- with one present, the
      same run scanned 4 files and reported 2 findings instead of 1.
    * The dropped set, enumerated with one identical vulnerable file per
      candidate path: ``*_test.go`` AT ANY DEPTH, plus the ``test/`` and
      ``tests/`` directories. Python/TS test FILENAMES (``test_app.py``,
      ``app_test.py``, ``conftest.py``, ``app.test.ts``, ``app.spec.ts``,
      ``__tests__/``) are NOT excluded -- only the two directories are. So a Go
      repo following the language's own convention loses its ENTIRE suite
      regardless of layout, which is what happened to
      DevExtreme-Filter-Go-Language.

    Blast radius of shipping the file, measured against real clones with each
    caller's own ``opengrep-paths``: +49 newly-visible files in
    DevExtreme-Filter-Go-Language (its whole ``_test.go`` suite), +176 here,
    and ZERO new findings in 10 of 11 repos.
    """

    IGNORE_TEMPLATE = ROOT / "docs" / "lean-gate" / "semgrepignore.template"
    ROOT_IGNORE = ROOT / ".semgrepignore"

    def _ignore_entries(self, path: Path) -> list:
        """Return the non-comment, non-blank lines of a semgrepignore file."""
        lines = path.read_text(encoding="utf-8").splitlines()
        return [s for s in (raw.strip() for raw in lines) if s and not s.startswith("#")]

    def test_lean_gate_ships_a_semgrepignore_template(self) -> None:
        """Callers need a copyable template, like biome/pre-commit already have."""
        self.assertTrue(
            self.IGNORE_TEMPLATE.is_file(),
            "docs/lean-gate/semgrepignore.template must exist so a caller can adopt an"
            " explicit gate-4 scan set instead of inheriting the engine default",
        )

    def test_platform_itself_ships_an_explicit_semgrepignore(self) -> None:
        """The control plane must not inherit the very default it warns callers about."""
        self.assertTrue(self.ROOT_IGNORE.is_file(), ".semgrepignore must exist at the repo root")

    def test_scan_set_does_not_exclude_first_party_test_code(self) -> None:
        """Excluding tests/ is the defect being fixed; re-adding it would restore it."""
        for path in (self.IGNORE_TEMPLATE, self.ROOT_IGNORE):
            for entry in self._ignore_entries(path):
                stripped = entry.rstrip("/").lstrip("*/")
                self.assertNotIn(
                    stripped,
                    {"test", "tests", "spec", "specs", "__tests__"},
                    f"{path.name}: '{entry}' re-excludes first-party test code, which is exactly the"
                    " silent hole this file exists to close",
                )

    def test_vendor_exclusions_are_root_anchored(self) -> None:
        """``**/vendor/`` alone does NOT match a root-level vendor/ on opengrep v1.22.0.

        Measured with a positive control (3 vulnerable files: ``src/a.go``,
        ``vendor/pkg/b.go``, ``app/vendor/pkg/c.go``):

        =====================  ==============================================
        semgrepignore entry    rule fired on
        =====================  ==============================================
        (none)                 all three
        ``**/vendor/``         ``src/a.go`` AND ``vendor/pkg/b.go``  <-- leak
        ``vendor/``            ``src/a.go`` only
        =====================  ==============================================

        So a bare ``**/`` prefix silently fails open for the root-level tree,
        with no warning on stderr. Any vendor exclusion must carry the
        root-anchored form too.
        """
        for path in (self.IGNORE_TEMPLATE, self.ROOT_IGNORE):
            entries = self._ignore_entries(path)
            for entry in entries:
                if entry.startswith("**/") and entry.rstrip("/").endswith("vendor"):
                    root_anchored = entry[len("**/") :]
                    self.assertIn(
                        root_anchored,
                        entries,
                        f"{path.name}: '{entry}' does not match a ROOT-level '{root_anchored}' on opengrep v1.22.0;"
                        " add the root-anchored form alongside it",
                    )

    def test_gate4_surfaces_an_inherited_scan_set_instead_of_staying_silent(self) -> None:
        """A caller with no .semgrepignore must be TOLD, not silently under-scanned."""
        text = (ROOT / ".github" / "workflows" / "reusable-quality.yml").read_text(encoding="utf-8")
        start = text.find("- name: gate-sast opengrep")
        self.assertNotEqual(start, -1, "gate-sast opengrep step is missing")
        block = text[start : text.find("- name:", start + 1)]
        self.assertIn(
            ".semgrepignore",
            block,
            "gate-4 must reference .semgrepignore so an inherited scan set is visible",
        )
        # ``::warning title=...::`` is the annotated form; match the prefix so
        # either shape counts, but require it to be a WARNING and not an error.
        self.assertIn(
            "::warning",
            block,
            "gate-4 must WARN when the caller ships no explicit scan set",
        )
        self.assertNotIn(
            "::error",
            block,
            "gate-4 must NOT block on a missing .semgrepignore: the charter is"
            " additive-only and every one of today's 10 affected callers would go"
            " red at once. Warn, ship the template, then require it later.",
        )
        self.assertNotIn(
            "exit 1",
            block,
            "gate-4 must not hard-fail on a missing .semgrepignore",
        )
        # USE-vs-MENTION: the step body deliberately DOCUMENTS why this flag must
        # not be used, so a plain substring check over the whole block flags its
        # own explanation. Discriminate by stripping shell comments first and
        # asserting only against what actually executes.
        executed = "\n".join(line for line in block.splitlines() if not line.lstrip().startswith("#"))
        self.assertNotIn(
            "--semgrepignore-filename",
            executed,
            "opengrep v1.22.0 DOCUMENTS --semgrepignore-filename in `scan --help` (line 405)"
            " but its parser REJECTS it (exit 2, 'No such option'), verified against a"
            " known-fake flag as a control; passing it would break gate-4 on every caller",
        )
        self.assertNotIn(
            "--x-ignore-semgrepignore-files",
            executed,
            "--x-ignore-semgrepignore-files does restore the test tree, but it discards ANY"
            " .semgrepignore the caller wrote, silently undoing their deliberate exclusions"
            " (agent-skills-toolchain's reasoned file is the live counter-example)",
        )
        # Guard the discriminator itself: the mention MUST still be present in
        # the comments, or this test would pass vacuously on a block that simply
        # dropped the explanation.
        self.assertIn("--semgrepignore-filename", block, "the rationale comment must stay")


class CuratedRulesetDataflowTests(unittest.TestCase):
    """The syntax-only limitation of the curated rules must stay DOCUMENTED.

    Measured on the pinned engine with DevExtreme's real 4-rule
    ``go-security.yml``: ``db.Query(fmt.Sprintf(...))`` fires
    ``go-sql-string-concat``, while the identical vulnerability written as two
    statements -- ``q := fmt.Sprintf(...)`` then ``db.Query(q)``, arguably the
    more idiomatic Go -- escapes all four rules. The file WAS scanned
    (``paths.scanned`` contains it), so this is a rule-precision gap, not a
    targeting artifact, which makes a clean zero much weaker evidence than it
    looks.

    This class deliberately does NOT assert that a ``mode: taint`` rule exists
    in the Python/JS rulesets. An earlier revision did, and the rule that
    satisfied it -- source "any f-string / %-format / .format()", sink
    "cursor.execute" -- passed a 6-bad/5-good corpus and scored 0 findings HERE
    (this repo has no database code) while producing 58 FALSE POSITIVES on the
    two repos that do: 32 SQLAlchemy ORM binds in momentstudio and 26
    constant-identifier interpolations in Reframe. Both of those repos gate on
    ``quality / quality`` as a REQUIRED check, so the assertion would have
    driven a fleet change that reddens two gates on non-defects.

    The lesson is the one that generalises: a green corpus plus a green
    control-plane repo is NOT evidence a rule is safe to ship to callers whose
    code shapes the corpus never contained. The registry entry carries the
    settling experiment (re-scan momentstudio ``backend/`` and Reframe
    ``sidecar/`` and require 0 findings BEFORE proposing the rule again).
    """

    RULESET_DIR = ROOT / ".quality" / "opengrep"
    REGISTRY_ENTRY = ROOT / "known-issues" / "QZ-SAST-001.yml"

    def test_syntax_only_limitation_is_recorded_in_the_known_issues_registry(self) -> None:
        """The gap must be findable, so nobody cites a syntax-only zero as proof."""
        self.assertTrue(
            self.REGISTRY_ENTRY.is_file(),
            "known-issues/QZ-SAST-001.yml must record that the curated rules match syntax"
            " only, so a clean gate-4 is not mistaken for absence of injection",
        )
        text = self.REGISTRY_ENTRY.read_text(encoding="utf-8")
        for expected in ("mode: taint", "false positive", "momentstudio", "Reframe"):
            self.assertIn(expected, text, "QZ-SAST-001 must keep the measured evidence")

    def test_python_and_js_rulesets_stay_free_of_the_overbroad_taint_rule(self) -> None:
        """Guard the retreat: re-adding the naive rule reddens two required gates."""
        for name in ("python-security.yaml", "javascript-security.yaml"):
            text = (self.RULESET_DIR / name).read_text(encoding="utf-8")
            if "mode: taint" not in text:
                continue
            # A taint rule here is allowed ONLY once its source is scoped to real
            # request input rather than any string formatting.
            self.assertNotIn(
                'pattern: f"...{$X}..."',
                text,
                f"{name}: an 'any f-string' taint source measured 58 false positives across"
                " momentstudio (SQLAlchemy ORM binds) and Reframe (constant identifier"
                " interpolation). Scope the source to request input and re-prove against"
                " those two trees first -- see known-issues/QZ-SAST-001.yml.",
            )
