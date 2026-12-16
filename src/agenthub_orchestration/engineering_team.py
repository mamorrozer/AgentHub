"""Host-owned E03 teams. No agent, script, budget or role comes from the job."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re

from n02 import protocol as p
from .host_profile import HostProfileError, SyntheticHostProfile

ROLES = ("plan", "left", "right", "review")
STEPS = {
    "plan": ([], ["plan.json"]),
    "left": (["plan"], ["edits.json"]),
    "right": (["plan"], ["edits.json"]),
    "review": (["plan", "left", "right"], ["candidate.zip", "review.json"]),
}


def require(valid, message):
    if not valid:
        raise p.DraftError("TEAM_CONFIGURATION", message)


def enrolled(cfg, project_id):
    return "synthetic_team" in getattr(cfg, "raw", {}).get("projects", {}).get(project_id, {})


def names(value, limit):
    require(isinstance(value, list) and 0 < len(value) <= limit
            and all(isinstance(x, str) and re.fullmatch(r"[\w.-]+(?:/[\w.-]+)*", x)
                    and len(x) <= 160 and not any(part in (".", "..") or part.endswith(".")
                                                 for part in x.split("/"))
                    for x in value), "invalid scope")
    require(len({x.casefold() for x in value}) == len(value), "duplicate scope")
    return sorted(value)


@dataclass(frozen=True)
class Team:
    profile: SyntheticHostProfile
    units: list

    def role(self, unit):
        return self.profile.service_for(unit["worker"])


def load(cfg, project_id, goal, *, rework_of=None):
    try:
        entry = cfg.raw["projects"][project_id]
        if cfg.source_path is not None:
            # A long-running supervisor must observe removals and policy changes.
            # Compare the entry without instantiating new roots or importing plugins.
            registry = json.loads(cfg.source_path.read_text(encoding="utf-8-sig"))
            require(registry["schema"] == cfg.raw["schema"]
                    and registry["projects"][project_id] == entry, "host registration changed")
        spec = entry["synthetic_team"]
        require(isinstance(spec, dict) and set(spec) - {"output_policy", "review_rework"} == {
            "manifest", "sha256", "roles", "inputs", "outputs", "checks"}, "invalid team")
        output_policy = spec.get("output_policy", "all")
        require(output_policy in ("all", "subset"), "invalid output policy")
        project = cfg.project_root(project_id).resolve()
        root = Path(cfg.data_root).resolve()
        path = Path(spec["manifest"]).resolve()
        require(not path.is_relative_to(project) and not path.is_relative_to(root)
                and path.is_relative_to(root.parent) and path.stat().st_size <= 262144
                and p.sha256_file(path) == spec["sha256"], "host manifest pin mismatch")
        profile = SyntheticHostProfile.load(path, data_root=root)
        require(profile.project == project and p.sha256_file(path) == spec["sha256"],
                "project or manifest changed")
        roles = spec["roles"]
        require(isinstance(roles, dict) and set(roles) == set(ROLES)
                and len(set(roles.values())) == len(profile.services) == len(ROLES),
                "need four dedicated services")
        inputs = names(spec["inputs"], 12)
        outputs = names(spec["outputs"], 12)
        pins = spec["checks"]
        require(isinstance(pins, dict) and all(isinstance(v, str)
                and re.fullmatch("[a-f0-9]{64}", v) for v in pins.values()),
                "every review check requires an expected SHA-256")
        checks = names(list(pins), 32)
        require(len(outputs) >= 2, "each implementation role needs a write scope")
        all_names = sorted(set(inputs + outputs))
        names(all_names, 24)
        for name in outputs:
            reserved = {"CON", "AUX", "PRN", "NUL", *{"COM%d" % i for i in range(1, 10)},
                        *{"LPT%d" % i for i in range(1, 10)}}
            require(not any(part.split(".", 1)[0].upper() in reserved for part in name.split("/")),
                    "reserved output filename")
            require(not p._sensitive(name) and not any(
                other.casefold().startswith(name.casefold() + "/") for other in all_names),
                "ambiguous or sensitive destination")
            target = project / "files" / name
            require(name in inputs or not target.exists(), "existing output must be an input")
        engine = Path(__file__).resolve().parents[1] / "engine"
        context = dict(schema="agenthub.synthetic-team/1", goal=goal, outputs=outputs, checks=checks,
                       manifest_sha256=spec["sha256"], roles=roles, expected_sha256=pins,
                       output_policy=output_policy,
                       worker_sha256=p.sha256_file(engine / "async_worker.py"),
                       runner_sha256=p.sha256_file(engine / "team_runner.py"))
        if "review_rework" in spec:
            policy = spec["review_rework"]
            require(isinstance(policy, dict) and set(policy) == {"max_launches", "owners"}
                    and type(policy["max_launches"]) is int and policy["max_launches"] == 4
                    and isinstance(policy["owners"], dict) and policy["owners"]
                    and set(policy["owners"]) <= set(checks)
                    and set(policy["owners"].values()) <= {"left", "right"},
                    "explicit four-launch correction and check owners required")
            context["review_rework"] = policy
            if rework_of:
                from .team_rework import feedback
                context["feedback"] = feedback(cfg, project_id, goal, rework_of, policy)
        units = []
        for role in ROLES:
            service = profile.service_for(roles[role])
            require(service is not None and service.provider.startswith("synthetic.")
                    and not service.script.is_relative_to(project)
                    and not service.script.is_relative_to(root), "invalid synthetic service")
            parents, artifacts = STEPS[role]
            prompt = json.dumps(dict(context, role=role, script_sha256=service.script_sha256,
                                     service_id=service.service_id),
                                sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            units.append(dict(unit_id=role, worker=service.provider, model=service.model,
                              prompt=prompt, inputs=inputs, expected_artifacts=artifacts,
                              timeout_seconds=120, depends_on=parents, runner_mode="host_team"))
        require(len({s.script_sha256 for s in profile.services}) == len(ROLES),
                "independent role implementations required")
        return Team(profile, units)
    except p.DraftError:
        raise
    except (KeyError, OSError, TypeError, HostProfileError, ValueError) as exc:
        raise p.DraftError("TEAM_CONFIGURATION", "invalid or changed team configuration") from exc


def live(cfg, admission):
    """Reconstruct the host plan for every unit, including after a process restart."""
    team = load(cfg, admission["project_id"], admission["goal"],
                rework_of=admission.get("rework_of"))
    require(len(team.units) == len(admission["units"]) == admission["max_launches"],
            "incomplete team")
    for expected, unit in zip(team.units, admission["units"]):
        if dict(unit, inputs=[item["path"] for item in unit["inputs"]]) != expected:
            raise p.DraftError("TEAM_CHANGED", "team differs from approved plan")
    return team
