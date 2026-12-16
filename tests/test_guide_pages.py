import ast
import html
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit


ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "docs" / "guide"
SITE_URL = "https://junwoojeong100.github.io/claude-on-azure-databricks/"
SCALE = "databricks-litellm-scale.html"
PAGES = ("index.html", "databricks-direct.html", "databricks-litellm.html", SCALE)
EXTERNAL = ("http://", "https://", "mailto:", "data:")
# Documented, public Azure Databricks resource (application) ID used for OAuth scopes.
PUBLIC_GUIDS = {
    "2ff814a6-3304-4ab8-85cb-cd0e6f879c1d",
    "00000000-0000-0000-0000-000000000000",
}
SECRET_PATTERNS = {
    "Databricks PAT": re.compile(r"dapi[0-9a-f]{16,}"),
    "API key": re.compile(r"sk-[A-Za-z0-9_-]{20,}"),
    "JWT": re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\."),
    "bearer token": re.compile(r"Bearer\s+[A-Za-z0-9._-]{24,}"),
    "workspace host": re.compile(r"adb-\d{6,}\.\d+\.azuredatabricks\.net"),
}
GUID_RE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE
)


class PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.refs: list[tuple[str, str, str]] = []
        self.meta: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: value or "" for key, value in attrs}
        if values.get("id"):
            self.ids.add(values["id"])
        for attribute in ("src", "href", "poster"):
            if values.get(attribute):
                self.refs.append((tag, attribute, values[attribute]))
        if tag == "meta":
            key = values.get("property") or values.get("name")
            if key:
                self.meta[key] = values.get("content", "")


def parse(name: str) -> PageParser:
    parser = PageParser()
    parser.feed((SITE / name).read_text(encoding="utf-8"))
    return parser


def local_target(page: str, reference: str) -> tuple[Path, str] | None:
    if reference.startswith(EXTERNAL):
        return None
    parts = urlsplit(reference)
    path = (SITE / page) if not parts.path else (SITE / unquote(parts.path)).resolve()
    return path, parts.fragment


def used_assets() -> set[Path]:
    used: set[Path] = set()
    for name in PAGES:
        page = parse(name)
        for _, _, reference in page.refs:
            target = local_target(name, reference)
            if target:
                used.add(target[0])
        image = page.meta.get("og:image", "")
        if image.startswith(SITE_URL):
            used.add((SITE / image[len(SITE_URL):]).resolve())
    return used


def litellm_section(start: str, end: str) -> str:
    text = (SITE / "databricks-litellm.html").read_text(encoding="utf-8")
    return text[text.index(start) : text.index(end)]


def code_blocks(section: str) -> list[str]:
    return [
        html.unescape(re.sub(r"<[^>]+>", "", block))
        for block in re.findall(r"<pre><code>(.*?)</code></pre>", section, re.DOTALL)
    ]


def scale_text() -> str:
    return (SITE / SCALE).read_text(encoding="utf-8")


def scale_section(start: str, end: str) -> str:
    text = scale_text()
    return text[text.index(start) : text.index(end)]


def scale_code_blocks() -> list[tuple[str, str]]:
    return [
        (language, html.unescape(re.sub(r"<[^>]+>", "", block)))
        for language, block in re.findall(
            r'<span class="lang">(\w+)</span>.*?<pre><code>(.*?)</code></pre>',
            scale_text(),
            re.DOTALL,
        )
    ]


class GuidePagesTests(unittest.TestCase):
    def test_site_root_has_index_and_both_guides(self) -> None:
        for name in PAGES:
            self.assertTrue((SITE / name).is_file(), f"{name} is missing")
        index_links = {reference for _, _, reference in parse("index.html").refs}
        self.assertIn("databricks-direct.html", index_links)
        self.assertIn("databricks-litellm.html", index_links)

    def test_existing_litellm_path_is_linked_from_every_entry_point(self) -> None:
        target = "databricks-litellm.html#existing"
        self.assertIn("existing", parse("databricks-litellm.html").ids)
        for name in ("index.html", "databricks-direct.html"):
            with self.subTest(page=name):
                references = {reference for _, _, reference in parse(name).refs}
                self.assertIn(target, references)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn(SITE_URL + target, readme)

    def test_existing_litellm_section_routes_to_every_step(self) -> None:
        html = (SITE / "databricks-litellm.html").read_text(encoding="utf-8")
        section = html[html.index('id="existing"') : html.index('id="s1"')]
        for step in range(1, 9):
            with self.subTest(step=step):
                self.assertIn(f'href="#s{step}"', section)
        next_steps = section[section.index('id="existing-next"') :]
        self.assertIn('href="#s1"', next_steps)
        self.assertIn('href="#s6"', next_steps)

    def test_new_install_path_is_linked_from_every_entry_point(self) -> None:
        target = "databricks-litellm.html#s1"
        for name in ("index.html", "databricks-direct.html"):
            with self.subTest(page=name):
                references = {reference for _, _, reference in parse(name).refs}
                self.assertIn(target, references)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn(SITE_URL + target, readme)

    def test_start_here_chooser_links_every_starting_point(self) -> None:
        chooser = litellm_section('id="s0"', 'id="existing"')
        for target in [f"#s{step}" for step in range(1, 9)] + ["#existing"]:
            with self.subTest(target=target):
                self.assertIn(f'href="{target}"', chooser)

    def test_new_install_flow_is_self_contained(self) -> None:
        config = litellm_section('id="s3"', 'id="s4"')
        start = litellm_section('id="s4"', 'id="s5"')
        cleanup = litellm_section('id="s10"', "</main>")
        self.assertIn("~/litellm-gateway/config.yaml", config)
        fresh = next(
            code for code in code_blocks(start) if "mkdir -p ~/litellm-gateway" in code
        )
        for required in (
            "LITELLM_KEY=",
            "docker run",
            '-e LITELLM_MASTER_KEY="$LITELLM_KEY"',
            "-e DATABRICKS_API_BASE",
            "-e DATABRICKS_API_KEY",
            "/v1/models",
            'echo "LiteLLM key:',
        ):
            with self.subTest(required=required):
                self.assertIn(required, fresh)
        self.assertLess(start.index('id="s4-fresh"'), start.index("(1) 기존 서버"))
        self.assertIn("rm -rf ~/litellm-gateway", cleanup)

    def test_settings_fallback_exists_for_a_missing_settings_file(self) -> None:
        prerequisites = litellm_section('id="s1"', 'id="s2"')
        step = litellm_section('id="s6"', 'id="s7"')
        self.assertIn('href="#s6-nosettings"', prerequisites)
        fallback = step[step.index('id="s6-nosettings"') :]
        settings = json.loads(
            next(code for code in code_blocks(fallback) if code.lstrip().startswith("{"))
        )
        self.assertEqual(settings["model"], "databricks-claude-opus-5-5")
        self.assertEqual(
            set(settings["env"]),
            {
                "ANTHROPIC_BASE_URL",
                "ANTHROPIC_AUTH_TOKEN",
                "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS",
            },
        )

    def test_cleanup_does_not_delete_an_existing_server(self) -> None:
        cleanup = litellm_section('id="s10"', "</main>")
        self.assertLess(
            cleanup.index('href="#s10-existing"'), cleanup.index("docker rm -f litellm")
        )
        existing = cleanup[cleanup.index('id="s10-existing"') :]
        self.assertIn("/model/delete", existing)
        self.assertNotIn("docker rm", existing)
        self.assertNotIn("az group delete", existing)

    def test_scale_guide_is_linked_from_every_entry_point(self) -> None:
        references = {reference for _, _, reference in parse("index.html").refs}
        self.assertIn(SCALE, references)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn(SITE_URL + SCALE, readme)

    def test_scale_guide_walks_through_the_ui_connection(self) -> None:
        ids = parse(SCALE).ids
        for step in range(11):
            with self.subTest(step=step):
                self.assertIn(f"s{step}", ids)
        ui = scale_section('id="s5"', 'id="s6"')
        labels = (
            "LLM Credentials",
            "Add Credential",
            "Add Model",
            "Public Model Name",
            "Existing Credentials",
            "Test Connect",
            "/v1/messages",
        )
        positions = [ui.index(label) for label in labels]
        self.assertEqual(positions, sorted(positions))
        for screenshot in ("credential", "credentials", "add-model", "test-connect", "models"):
            with self.subTest(screenshot=screenshot):
                self.assertIn(f"assets/img/ui-lite-{screenshot}.webp", ui)

    @unittest.skipUnless(shutil.which("bash"), "bash is required")
    def test_scale_guide_code_blocks_are_valid(self) -> None:
        blocks = scale_code_blocks()
        self.assertTrue({"bash", "json", "python", "yaml"} <= {lang for lang, _ in blocks})
        for index, (language, code) in enumerate(blocks, start=1):
            with self.subTest(block=index, language=language):
                if language == "json":
                    json.loads(code)
                elif language == "python":
                    ast.parse(code)
                elif language == "bash":
                    result = subprocess.run(
                        ["bash", "-n"], input=code, text=True, capture_output=True, check=False
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)

    def test_scale_guide_server_config_is_pinned_and_keeps_secrets_in_the_environment(self) -> None:
        yaml_blocks = [code for language, code in scale_code_blocks() if language == "yaml"]
        config = next(code for code in yaml_blocks if "coordination_redis:" in code)
        for required in (
            "master_key: os.environ/LITELLM_MASTER_KEY",
            "database_url: os.environ/DATABASE_URL",
            "store_model_in_db: true",
            "coordination_redis:",
            "default_key_generate_params:",
            "num_retries: 0",
        ):
            with self.subTest(required=required):
                self.assertIn(required, config)
        self.assertNotIn("allow_requests_on_db_unavailable: true", config)
        compose = next(code for code in yaml_blocks if "services:" in code)
        self.assertRegex(compose, r"image: ghcr\.io/berriai/litellm:v\d+\.\d+\.\d+\s")
        self.assertNotIn("main-stable", compose)

    def test_scale_guide_settings_reuse_the_multi_model_picker(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "configure_claude_code", ROOT / "scripts" / "configure_claude_code.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        settings = json.loads(
            next(
                code
                for language, code in scale_code_blocks()
                if language == "json" and "ANTHROPIC_BASE_URL" in code
            )
        )
        env = settings["env"]
        for key, value in module.MODEL_ENV.items():
            with self.subTest(key=key):
                self.assertEqual(env.get(key), value)
        self.assertIn("apiKeyHelper", settings)
        self.assertNotIn("ANTHROPIC_AUTH_TOKEN", env)
        self.assertIn("CLAUDE_CODE_MAX_OUTPUT_TOKENS", env)

    def test_scale_guide_key_script_never_overwrites_the_issued_keys_file(self) -> None:
        script = next(code for language, code in scale_code_blocks() if language == "python")
        self.assertIn("os.O_EXCL", script)
        self.assertIn("0o600", script)

    def test_scale_guide_covers_connecting_to_an_existing_litellm_server(self) -> None:
        text = scale_text()
        ids = parse(SCALE).ids
        for anchor in (
            "existing",
            "existing-check",
            "existing-config",
            "existing-connect",
            "existing-keys",
            "existing-yaml",
            "existing-rollback",
        ):
            with self.subTest(anchor=anchor):
                self.assertIn(anchor, ids)
        self.assertLess(text.index('id="s0"'), text.index('id="existing"'))
        self.assertLess(text.index('id="existing"'), text.index('id="s1"'))
        self.assertIn('href="#existing"', text[text.index('class="toc"') : text.index("<main")])
        self.assertIn('href="#existing"', scale_section('id="s0-start"', 'id="s0-scope"'))
        for step, following in (("s3", "s4"), ("s4", "s5")):
            with self.subTest(skipped_step=step):
                self.assertIn(
                    'href="#existing', scale_section(f'id="{step}"', f'id="{following}"')
                )
        existing = scale_section('id="existing"', 'id="s1"')
        self.assertIn("assets/img/ui-lite-advanced.webp", scale_section('id="s5"', 'id="s6"'))
        for required in (
            "store_model_in_db: true",
            "LITELLM_KEY_DEFAULTS",
            '{"num_retries": 0}',
            "/model/delete",
            "/credentials/databricks-claude",
        ):
            with self.subTest(required=required):
                self.assertIn(required, existing)

    def test_scale_guide_key_script_applies_key_defaults_from_the_environment(self) -> None:
        script = next(code for language, code in scale_code_blocks() if language == "python")
        requests: list[dict] = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                body = json.dumps({"key": "stub-key"}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def issue(defaults: dict | None) -> dict:
            with tempfile.TemporaryDirectory() as directory:
                (Path(directory) / "issue_keys.py").write_text(script, encoding="utf-8")
                (Path(directory) / "developers.csv").write_text(
                    "email,team\nhong@contoso.com,platform\n", encoding="utf-8"
                )
                env = {
                    **os.environ,
                    "NO_PROXY": "127.0.0.1",
                    "LITELLM_BASE_URL": f"http://127.0.0.1:{server.server_port}",
                    "LITELLM_ADMIN_KEY": "admin",
                }
                env.pop("LITELLM_KEY_DEFAULTS", None)
                if defaults is not None:
                    env["LITELLM_KEY_DEFAULTS"] = json.dumps(defaults)
                result = subprocess.run(
                    [sys.executable, "issue_keys.py", "developers.csv", "issued.csv"],
                    cwd=directory,
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
            return requests[-1]

        sent = issue({"models": ["databricks-claude-haiku-5-5"], "max_budget": 200})
        self.assertEqual(sent["models"], ["databricks-claude-haiku-5-5"])
        self.assertEqual(sent["max_budget"], 200)
        self.assertEqual(sent["key_alias"], "dev-hong@contoso.com")
        sent = issue(None)
        self.assertNotIn("models", sent)
        self.assertEqual(sent["user_id"], "hong@contoso.com")

    def test_local_references_and_anchors_resolve(self) -> None:
        checked = 0
        for name in PAGES:
            for tag, attribute, reference in parse(name).refs:
                target = local_target(name, reference)
                if target is None:
                    continue
                checked += 1
                path, fragment = target
                with self.subTest(page=name, reference=reference):
                    self.assertTrue(path.is_file(), f"<{tag} {attribute}> target not found")
                    if fragment and path.suffix == ".html":
                        self.assertIn(
                            unquote(fragment),
                            parse(path.name).ids,
                            "anchor does not exist",
                        )
        self.assertGreater(checked, 0)

    def test_pages_load_nothing_from_third_parties(self) -> None:
        for name in PAGES:
            for tag, attribute, reference in parse(name).refs:
                if tag in {"script", "img", "source", "video"} or attribute == "poster":
                    with self.subTest(page=name, reference=reference):
                        self.assertFalse(
                            reference.startswith(("http://", "https://")),
                            f"<{tag}> must be served from the site itself",
                        )

    def test_open_graph_image_ships_with_the_site(self) -> None:
        for name in PAGES:
            image = parse(name).meta.get("og:image", "")
            with self.subTest(page=name):
                self.assertTrue(image.startswith(SITE_URL), "og:image must be an absolute Pages URL")
                self.assertTrue((SITE / image[len(SITE_URL):]).is_file(), "og:image file is missing")

    def test_every_asset_is_referenced(self) -> None:
        used = used_assets()
        for asset in sorted((SITE / "assets").rglob("*")):
            if asset.is_file() and not asset.name.startswith("."):
                with self.subTest(asset=asset.relative_to(SITE)):
                    self.assertIn(asset.resolve(), used, "asset is not used by any page")

    def test_pages_contain_no_credentials_or_resource_ids(self) -> None:
        for name in PAGES:
            text = (SITE / name).read_text(encoding="utf-8")
            for label, pattern in SECRET_PATTERNS.items():
                with self.subTest(page=name, kind=label):
                    self.assertIsNone(pattern.search(text), f"{label} found")
            with self.subTest(page=name, kind="GUID"):
                unexpected = {g.lower() for g in GUID_RE.findall(text)} - PUBLIC_GUIDS
                self.assertFalse(unexpected, "subscription/tenant IDs must not be published")

    def test_pages_workflow_publishes_the_site_directory(self) -> None:
        workflow = (ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
        match = re.search(r"^\s+path:\s*(\S+)\s*$", workflow, re.MULTILINE)
        self.assertIsNotNone(match, "upload path is missing")
        self.assertEqual((ROOT / match.group(1)).resolve(), SITE.resolve())
        self.assertRegex(workflow, r"push:\s*\n\s+branches:\s*\n\s+- main")
        self.assertIn("actions/deploy-pages@", workflow)


if __name__ == "__main__":
    unittest.main()
