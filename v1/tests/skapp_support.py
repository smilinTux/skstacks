"""Helpers for the skapp tests: load the role's validator by file path (the way sk-estate
does) and run the deploy play's own fact tasks through plain Jinja.

The play computes the router rule, the middleware list, the hostname and the secret table
in `set_fact` tasks. Tests must not keep a second copy of those expressions, so this module
reads them out of deploy_skapp-<env>.yml and evaluates them with Ansible-like filters. A
change to the play's expressions is then exercised by every render test.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import jinja2
import jinja2.nativetypes
import yaml

ROLE = Path(__file__).resolve().parents[1] / "ansible" / "optional" / "skapp"
SCHEMA_PATH = ROLE / "app_schema.py"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "skapp"


def default_cidrs() -> list:
    """The role's default private client networks (the one place they are written)."""
    return yaml.safe_load((ROLE / "vars" / "defaults.yml").read_text())["skapp_default_private_cidrs"]


def load_schema():
    """The validator, loaded by file path exactly as sk-estate loads it."""
    spec = importlib.util.spec_from_file_location("skstacks_app_schema", SCHEMA_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _regex_replace(value, pattern, repl=""):
    return re.sub(pattern, repl, str(value))


def _dict2items(d):
    return [{"key": k, "value": v} for k, v in d.items()]


def _items2dict(items):
    return {i["key"]: i["value"] for i in items}


def _difference(a, b):
    return [x for x in a if x not in b]


def _unique(seq):
    out = []
    for x in seq:
        if x not in out:
            out.append(x)
    return out


def _bool(value):
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _match(value, pattern):
    return re.match(pattern, str(value)) is not None


FILTERS = {
    "to_json": lambda v: json.dumps(v),
    "from_json": lambda v: json.loads(v),
    "bool": _bool,
    "hash": lambda v, algo="sha1": hashlib.new(algo, str(v).encode()).hexdigest(),
    "dict2items": _dict2items,
    "items2dict": _items2dict,
    "difference": _difference,
    "unique": _unique,
    "regex_replace": _regex_replace,
    "split": lambda v, sep=None: str(v).split(sep),
    "trim": lambda v: str(v).strip(),
}
TESTS = {"search": lambda v, p: re.search(p, str(v)) is not None, "match": _match, "equalto": lambda a, b: a == b}


def _env(native: bool):
    cls = jinja2.nativetypes.NativeEnvironment if native else jinja2.Environment
    env = cls(undefined=jinja2.StrictUndefined, trim_blocks=True)
    env.filters.update(FILTERS)
    env.tests.update(TESTS)
    return env


def _walk(tasks):
    for task in tasks or []:
        yield task
        for part in ("block", "rescue", "always"):
            if part in task:
                yield from _walk(task[part])


def play(env_name: str = "prod") -> list:
    plays = yaml.safe_load((ROLE / f"deploy_skapp-{env_name}.yml").read_text())
    return next(p for p in plays if p.get("hosts") == "selected_manager_group")["tasks"]


def tasks_named(env_name: str = "prod") -> dict:
    return {t["name"]: t for t in _walk(play(env_name)) if "name" in t}


def run_check(app_file: Path, tailnet_only: bool = False, cidrs=None, env="prod", cloudflared=False,
              domain="example.com", cluster="web-01", network_mode="shared", app_subnets=None,
              docker_probe=None) -> dict:
    """The play's validation step: the real command line, its JSON answer."""
    cmd = [sys.executable, str(SCHEMA_PATH), str(app_file), "--tailnet-only", str(tailnet_only).lower(),
           "--env", env, "--cloudflared", str(cloudflared).lower(), "--domain", domain, "--cluster", cluster]
    if cidrs is not None:
        cmd += ["--private-cidrs", json.dumps(cidrs)]
    if docker_probe is not None:
        cmd += ["--docker-probe", docker_probe]
    if app_subnets is not None and network_mode == "shared":
        cmd += ["--app-subnets", json.dumps(app_subnets)]   # other apps' per-app networks are declared even in shared mode
    if network_mode != "shared":
        cmd += ["--network-mode", network_mode, "--app-subnets", json.dumps(app_subnets or {}),
                "--registry", str(ROLE.parents[1] / "shared" / "networks")]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert proc.returncode in (0, 1), proc.stderr
    return {"rc": proc.returncode, "stdout": proc.stdout}


class Deployment:
    """One app on one env: the facts the play computes and the files it would render."""

    def __init__(self, tmp: Path, app: dict, vault: dict | None = None, env: str = "prod",
                 tailnet_only: bool | None = None, cidrs=None, gateway: str = "198.51.100.1",
                 domain: str = "example.com", cluster: str = "web-01"):
        self.env_name = env
        self.vault = dict(vault or {})
        if tailnet_only is not None:
            self.vault["TAILNET_ONLY"] = tailnet_only
        if cidrs is not None:
            self.vault["PRIVATE_CLIENT_CIDRS"] = cidrs
        app_file = tmp / f"{app.get('name', 'app')}.yml"
        app_file.write_text(yaml.safe_dump(app))
        self.app = app
        self.tasks = tasks_named(env)
        self.ctx = {"env": env, "domain": domain, "cluster_name": cluster, "skapp": self.vault,
                    "skapp_app": app.get("name"), "skapp_state": "present", "playbook_dir": str(ROLE),
                    "skapp_apps_dir": str(tmp), "skapp_app_path": str(app_file)}
        self.ctx["skapp_default_private_cidrs"] = default_cidrs()
        self.ctx["skapp_def"] = yaml.safe_load(app_file.read_text())
        self.ctx["skapp_check"] = run_check(
            app_file, bool(self.vault.get("TAILNET_ONLY", False)),
            self.vault.get("PRIVATE_CLIENT_CIDRS", default_cidrs()), env=env,
            cloudflared=bool(self.vault.get("CLOUDFLARED", False)),
            domain=self.vault.get("DOMAIN") or domain, cluster=self.vault.get("CLUSTERNAME") or cluster,
            network_mode=self.vault.get("NETWORK_MODE", "shared"), app_subnets=self.vault.get("APP_SUBNETS"))
        self.ctx["skapp_gateway_out"] = {"stdout": gateway}
        self.ctx["skapp_state"] = "present"
        self.check_ok = json.loads(self.ctx["skapp_check"]["stdout"])["ok"]

    def _facts(self, name):
        task = self.tasks[name]
        env = _env(native=True)
        # a set_fact task's keys all see the context from BEFORE the task
        new = {}
        for key, expr in task["set_fact"].items():
            new[key] = env.from_string(expr).render(**self.ctx) if isinstance(expr, str) else expr
        self.ctx.update(new)

    def assert_passes(self, name) -> str | None:
        """Evaluate an assert task's `that` for every loop item. Returns the fail_msg or None."""
        task = self.tasks[name]
        env = _env(native=True)
        items = [None]
        if "loop" in task:
            items = env.from_string(task["loop"]).render(**self.ctx) if isinstance(task["loop"], str) else task["loop"]
        for item in items:
            ctx = dict(self.ctx, item=item)
            for cond in task["assert"]["that"]:
                if not env.from_string("{{ " + cond + " }}").render(**ctx):
                    return _env(False).from_string(task["assert"]["fail_msg"]).render(**ctx).strip()
        return None

    def run(self) -> "Deployment":
        if not self.check_ok:
            raise ValueError(json.loads(self.ctx["skapp_check"]["stdout"])["errors"])
        order = ["Resolve the estate's settings", "Resolve the edge middleware names",
                 "Compute the app's hostname, rule and middlewares", "Compute the router rule",
                 "Resolve this app's secret values"]
        self._facts(order[0])
        # the settings task reads `skapp` itself, so do it first, then the rest in play order
        for name in order[1:]:
            self._facts(name)
        return self

    def fail_for(self, name):
        return self.assert_passes(name)

    @property
    def effective(self):
        return self.ctx["skapp_effective"]

    def compose(self) -> dict:
        text = self.compose_text()
        return yaml.safe_load(text)

    def compose_text(self) -> str:
        src = (ROLE / "src" / "stack" / "skapp.yml.j2").read_text()
        return _env(False).from_string(src).render(**self.ctx)

    def secret_env_file(self) -> str:
        """The content of the 0600 env file the play writes when secret_env is on."""
        task = self.tasks["Write the secret_env env file (root only, never logged; the stack file only names it)"]
        return _env(False).from_string(task["copy"]["content"]).render(**self.ctx)

    def route_text(self) -> str:
        self.ctx.setdefault("skapp_gateway", self.vault.get("HOST_GATEWAY") or self.ctx["skapp_gateway_out"]["stdout"])
        src = (ROLE / "src" / "route" / "skapp-route.yml.j2").read_text()
        return _env(False).from_string(src).render(**self.ctx)

    def route(self) -> dict:
        return yaml.safe_load(self.route_text())

    def labels(self) -> dict:
        out = {}
        for lbl in self.compose()["services"]["app"]["deploy"]["labels"]:
            k, _, v = lbl.partition("=")
            out[k] = v
        return out


def container(**over) -> dict:
    app = {"schema": 1, "name": "notes", "kind": "container",
           "image": "ghcr.io/example/notes:1.4.2@sha256:" + "a" * 64, "port": 3000}
    app.update(over)
    return app


def host(**over) -> dict:
    app = {"schema": 1, "name": "grafana", "kind": "host", "port": 3000}
    app.update(over)
    return app
