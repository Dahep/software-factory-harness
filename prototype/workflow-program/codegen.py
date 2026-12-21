#!/usr/bin/env python3
"""
Workflow codegen and compile-step validator for Factory's Roc workflow program (#12, #19, #33).

Reads:
  - workflow/workflow.toml (state graph, payload schemas, declared project-owned skills)
  - workflow/roster.toml   (neutral role seats and adapter bindings)
  - skills/<name>/SKILL.md (project-owned skill files, hashed into workflow_digest)

Validates (#12 + #33 compile-step rejections):
  - Entry exists and is a `work` state
  - At least one `terminal` state with valid disposition (`merged` | `abandoned` | `failed`)
  - Every state has valid kind (`work` | `wait` | `terminal`) and non-empty payload schema
  - Allowed targets exist; `work` states have >= 1 target; `terminal` states have 0 targets
  - Every declared state is reachable from `entry` (BFS)
  - Every declared project skill exists as `<skills.dir>/<name>/SKILL.md` and is non-empty
  - Every seat in `roster.toml` has `provider` and `model`

Emits:
  - workflow/Generated.roc (typed payloads, WorkState, Next<State>, AnyState, SeatId, SkillId,
    pinned skill digests, workflow_digest, activation codec)
  - workflow/main.roc      (exhaustive `dispatch!` across every `work` state in WorkState)
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

ALLOWED_KINDS = {"work", "wait", "terminal"}
ALLOWED_TYPES = {"Str", "U64", "Bool"}
ALLOWED_DISPOSITIONS = {"merged", "abandoned", "failed"}


def to_pascal(name: str) -> str:
    parts = [p for p in name.replace("-", "_").split("_") if p]
    return "".join(p[0].upper() + p[1:] for p in parts)


def to_snake(name: str) -> str:
    return name.replace("-", "_")


@dataclass(frozen=True)
class SkillRecord:
    name: str
    tag: str
    path: Path
    sha256: str


@dataclass(frozen=True)
class SeatRecord:
    name: str
    tag: str
    role: str
    provider: str
    model: str
    options: tuple[str, ...]


@dataclass(frozen=True)
class StateRecord:
    name: str
    tag: str
    kind: str
    group: str
    allowed: tuple[str, ...]
    payload: tuple[tuple[str, str], ...]
    disposition: str
    tracker_effect: str


@dataclass(frozen=True)
class CompiledSpec:
    workflow_id: str
    entry: str
    workflow_digest: str
    states: dict[str, StateRecord]
    seats: dict[str, SeatRecord]
    skills: dict[str, SkillRecord]
    mediated_caps: dict[str, int]
    skills_dir: Path


class ValidationError(Exception):
    pass


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_and_validate(workflow_toml: Path, roster_toml: Path) -> CompiledSpec:
    wf_raw = workflow_toml.read_bytes()
    ro_raw = roster_toml.read_bytes()
    wf = tomllib.loads(wf_raw.decode("utf-8"))
    ro = tomllib.loads(ro_raw.decode("utf-8"))

    errors: list[str] = []

    workflow_id = wf.get("workflow_id", "")
    if not workflow_id:
        errors.append("missing workflow_id in workflow.toml")

    entry = wf.get("entry", "")
    raw_states = wf.get("states", {})
    if not isinstance(raw_states, dict) or not raw_states:
        errors.append("workflow.toml declares no [states.*]")
        raise ValidationError("\n".join(errors))

    states: dict[str, StateRecord] = {}
    for sname, cfg in raw_states.items():
        kind = cfg.get("kind", "")
        if kind not in ALLOWED_KINDS:
            errors.append(f"state {sname!r}: invalid kind {kind!r} (expected one of {sorted(ALLOWED_KINDS)})")
        allowed = tuple(cfg.get("allowed", []))
        if kind == "terminal" and allowed:
            errors.append(f"terminal state {sname!r} must not declare allowed transitions")
        if kind in ("work", "wait") and not allowed:
            errors.append(f"{kind} state {sname!r} must declare at least one allowed target")
        disposition = cfg.get("disposition", "")
        if kind == "terminal" and disposition not in ALLOWED_DISPOSITIONS:
            errors.append(f"terminal state {sname!r}: invalid disposition {disposition!r}")
        raw_payload = cfg.get("payload", {})
        if not isinstance(raw_payload, dict) or not raw_payload:
            errors.append(f"state {sname!r}: missing payload schema")
        payload_items: list[tuple[str, str]] = []
        for fname, ftype in raw_payload.items():
            if ftype not in ALLOWED_TYPES:
                errors.append(f"state {sname!r} field {fname!r}: unsupported type {ftype!r} (allowed {sorted(ALLOWED_TYPES)})")
            payload_items.append((fname, ftype))
        states[sname] = StateRecord(
            name=sname,
            tag=to_pascal(sname),
            kind=kind,
            group=cfg.get("group", ""),
            allowed=allowed,
            payload=tuple(payload_items),
            disposition=disposition,
            tracker_effect=cfg.get("tracker_effect", ""),
        )

    if entry not in states:
        errors.append(f"entry state {entry!r} is not declared")
    elif states[entry].kind != "work":
        errors.append(f"entry state {entry!r} must have kind = 'work' (got {states[entry].kind!r})")

    terminals = [s for s in states.values() if s.kind == "terminal"]
    if not terminals:
        errors.append("workflow must declare at least one terminal state")

    # Target closure
    for s in states.values():
        for tgt in s.allowed:
            if tgt not in states:
                errors.append(f"state {s.name!r}: allowed target {tgt!r} is not declared")

    # Reachability from entry
    if entry in states:
        seen = {entry}
        q = collections.deque([entry])
        while q:
            cur = q.popleft()
            for nxt in states[cur].allowed:
                if nxt in states and nxt not in seen:
                    seen.add(nxt)
                    q.append(nxt)
        unreachable = sorted(set(states.keys()) - seen)
        if unreachable:
            errors.append(f"unreachable states from entry {entry!r}: {unreachable}")

    # Project-owned skills (#33)
    skills_cfg = wf.get("skills", {})
    skills_dir_rel = skills_cfg.get("dir", "../skills")
    skills_dir = (workflow_toml.parent / skills_dir_rel).resolve()
    declared_skills = skills_cfg.get("declared", [])
    if not declared_skills:
        errors.append("workflow.toml must declare at least one project-owned skill under [skills].declared")
    skills: dict[str, SkillRecord] = {}
    for sk_name in declared_skills:
        if sk_name in skills:
            errors.append(f"duplicate declared skill {sk_name!r}")
            continue
        sk_path = skills_dir / sk_name / "SKILL.md"
        if not sk_path.is_file():
            errors.append(f"declared skill {sk_name!r} missing file {sk_path}")
            continue
        content = sk_path.read_bytes()
        if not content.strip():
            errors.append(f"declared skill {sk_name!r} file {sk_path} is empty")
            continue
        skills[sk_name] = SkillRecord(
            name=sk_name,
            tag=to_pascal(sk_name),
            path=sk_path,
            sha256=sha256_bytes(content),
        )

    # Roster seats
    raw_seats = ro.get("seats", {})
    if not isinstance(raw_seats, dict) or not raw_seats:
        errors.append("roster.toml declares no [seats.*]")
    seats: dict[str, SeatRecord] = {}
    for seat_name, cfg in raw_seats.items():
        provider = cfg.get("provider", "")
        model = cfg.get("model", "")
        if not provider or not model:
            errors.append(f"seat {seat_name!r} in roster.toml must declare provider and model")
        seats[seat_name] = SeatRecord(
            name=seat_name,
            tag=to_pascal(seat_name),
            role=cfg.get("role", "general"),
            provider=provider,
            model=model,
            options=tuple(cfg.get("options", [])),
        )

    if errors:
        raise ValidationError("Workflow compile validation failed:\n  - " + "\n  - ".join(errors))

    # Deterministic combined workflow digest (pins config + roster + every project-owned skill)
    digest_hasher = hashlib.sha256()
    digest_hasher.update(b"workflow.toml\0" + wf_raw + b"\0")
    digest_hasher.update(b"roster.toml\0" + ro_raw + b"\0")
    for sk_name in sorted(skills.keys()):
        digest_hasher.update(f"skill:{sk_name}:{skills[sk_name].sha256}\0".encode("utf-8"))
    workflow_digest = f"sha256:{digest_hasher.hexdigest()[:16]}"

    return CompiledSpec(
        workflow_id=workflow_id,
        entry=entry,
        workflow_digest=workflow_digest,
        states=states,
        seats=seats,
        skills=skills,
        mediated_caps=dict(wf.get("mediated_caps", {})),
        skills_dir=skills_dir,
    )


def render_generated_roc(spec: CompiledSpec) -> str:
    lines: list[str] = [
        "## GENERATED BY codegen.py FROM workflow.toml, roster.toml, and skills/ — DO NOT EDIT.",
        f"## workflow_id={spec.workflow_id} | workflow_digest={spec.workflow_digest}",
        "## Returning any undeclared target state, seat, or skill is a hard compile error in Roc.",
        "",
        "Generated :: [].{",
        f'\tworkflow_digest : Str',
        f'\tworkflow_digest = "{spec.workflow_digest}"',
        "",
        "\t# --- Closed harness-independent SeatId enum (generated from roster.toml) ---",
        "",
        "\tSeatId : [",
    ]
    for seat in spec.seats.values():
        lines.append(f"\t\t{seat.tag},")
    lines += [
        "\t]",
        "",
        "\tseat_id_to_str : SeatId -> Str",
        "\tseat_id_to_str = |s|",
        "\t\tmatch s {",
    ]
    for seat in spec.seats.values():
        lines.append(f'\t\t\t{seat.tag} => "{seat.name}"')
    lines += [
        "\t\t}",
        "",
        "\t# --- Closed project-owned SkillId enum + pinned content digests (#33) ---",
        "",
        "\tSkillId : [",
    ]
    for sk in spec.skills.values():
        lines.append(f"\t\t{sk.tag},")
    lines += [
        "\t]",
        "",
        "\tskill_id_to_str : SkillId -> Str",
        "\tskill_id_to_str = |s|",
        "\t\tmatch s {",
    ]
    for sk in spec.skills.values():
        lines.append(f'\t\t\t{sk.tag} => "{sk.name}"')
    lines += [
        "\t\t}",
        "",
        "\tskill_digest : SkillId -> Str",
        "\tskill_digest = |s|",
        "\t\tmatch s {",
    ]
    for sk in spec.skills.values():
        lines.append(f'\t\t\t{sk.tag} => "sha256:{sk.sha256[:16]}"')
    lines += [
        "\t\t}",
        "",
        "\t# --- Per-state immutable references-only payloads (#12) ---",
        "",
    ]

    for st in spec.states.values():
        fields_s = ", ".join(f"{fn} : {ft}" for fn, ft in st.payload)
        lines.append(f"\t{st.tag}Payload : {{ {fields_s} }}")

    work_states = [s for s in spec.states.values() if s.kind == "work"]

    lines += [
        "",
        "\t# --- Only `work` states enter handlers (`wait` and `terminal` have no handler) ---",
        "",
        "\tWorkState : [",
    ]
    for st in work_states:
        lines.append(f"\t\t{st.tag}({st.tag}Payload),")
    lines += [
        "\t]",
        "",
        "\t# --- Per-state allowed next states (`allowed : State -> [State]`, compiler-enforced) ---",
        "",
    ]

    for st in work_states:
        targets = ", ".join(f"{spec.states[t].tag}({spec.states[t].tag}Payload)" for t in st.allowed)
        lines.append(f"\tNext{st.tag} : [{targets}]")

    lines += [
        "",
        "\tAnyState : [",
    ]
    for st in spec.states.values():
        lines.append(f"\t\t{st.tag}({st.tag}Payload),")
    lines += [
        "\t]",
        "",
        "\tActivation : {",
        "\t\tactivation_id : Str,",
        "\t\tcause : Str,",
        "\t\tstate : WorkState,",
        "\t}",
        "",
        "\tdecode_activation : Str -> Try(Activation, [BadActivation(Str)])",
        "\tdecode_activation = |raw| {",
        '\t\tactivation_id = field(raw, "activation_id")',
        '\t\tcause = field(raw, "cause")',
        '\t\tkind = field(raw, "state")',
        "\t\tstate = match kind {",
    ]

    for st in work_states:
        exprs = []
        for fn, ft in st.payload:
            if ft == "Str":
                exprs.append(f'{fn}: field(raw, "{fn}")')
            elif ft == "U64":
                exprs.append(f'{fn}: parse_u64(field(raw, "{fn}"))')
            elif ft == "Bool":
                exprs.append(f'{fn}: field(raw, "{fn}") == "true"')
        rec = ", ".join(exprs)
        lines.append(f'\t\t\t"{st.name}" =>')
        lines.append(f"\t\t\t\tOk({st.tag}({{ {rec} }}))")

    lines += [
        "\t\t\t_ =>",
        '\t\t\t\tErr(BadActivation("unknown_or_non_work_state:${kind}"))',
        "\t\t}",
        "\t\tmatch state {",
        "\t\t\tOk(s) => Ok({ activation_id, cause, state: s })",
        "\t\t\tErr(e) => Err(e)",
        "\t\t}",
        "\t}",
        "",
        "\tencode_state : AnyState -> Str",
        "\tencode_state = |s|",
        "\t\tmatch s {",
    ]

    for st in spec.states.values():
        parts = [f'\\"state\\":\\"{st.name}\\"']
        for fn, ft in st.payload:
            if ft == "Str":
                parts.append(f'\\"{fn}\\":${{js(p.{fn})}}')
            elif ft == "U64":
                parts.append(f'\\"{fn}\\":\\"${{p.{fn}.to_str()}}\\"')
            elif ft == "Bool":
                parts.append(f'\\"{fn}\\":${{jb(p.{fn})}}')
        joined = ",".join(parts)
        lines.append(f"\t\t\t{st.tag}(p) =>")
        lines.append(f'\t\t\t\t"{{{joined}}}"')

    lines += [
        "\t\t}",
        "}",
        "",
        "js : Str -> Str",
        "js = |s| {",
        '\ts1 = Str.replace_each(s, "\\\\", "\\\\\\\\")',
        '\ts2 = Str.replace_each(s1, "\\"", "\\\\\\"")',
        '\ts3 = Str.replace_each(s2, "\\n", "\\\\n")',
        '\ts4 = Str.replace_each(s3, "\\r", "\\\\r")',
        '\ts5 = Str.replace_each(s4, "\\t", "\\\\t")',
        '\t"\\"${s5}\\""',
        "}",
        "",
        'jb : Bool -> Str',
        'jb = |b| if b { "\\"true\\"" } else { "\\"false\\"" }',
        "",
        "## Extract and unescape a flat JSON string field `\"key\":\"value\"` or `\"key\": \"value\"`.",
        "field : Str, Str -> Str",
        "field = |json, key| {",
        '\tneedle = "\\"${key}\\":"',
        "\tmatch Str.split_first(json, needle) {",
        '\t\tErr(_) => ""',
        "\t\tOk({ before: _, after }) => {",
        "\t\t\ttrimmed = Str.trim_start(after)",
        '\t\t\tmatch Str.split_first(trimmed, "\\"") {',
        '\t\t\t\tOk({ before: "", after: rest }) => unescape_json_str(take_json_string(rest))',
        '\t\t\t\t_ => ""',
        "\t\t\t}",
        "\t\t}",
        "\t}",
        "}",
        "",
        "## Scan bytes up to the first unescaped closing quote.",
        "take_json_string : Str -> Str",
        "take_json_string = |s| {",
        "\tbytes = Str.to_utf8(s)",
        "\tgo = |idx, escaped, acc|",
        "\t\tmatch List.get(bytes, idx) {",
        "\t\t\tErr(_) => acc",
        "\t\t\tOk(b) =>",
        "\t\t\t\tif escaped {",
        "\t\t\t\t\tgo(idx + 1, False, List.append(acc, b))",
        "\t\t\t\t} else if b == 92 {",
        "\t\t\t\t\tgo(idx + 1, True, List.append(acc, b))",
        "\t\t\t\t} else if b == 34 {",
        "\t\t\t\t\tacc",
        "\t\t\t\t} else {",
        "\t\t\t\t\tgo(idx + 1, False, List.append(acc, b))",
        "\t\t\t\t}",
        "\t\t}",
        "\tmatch Str.from_utf8(go(0, False, [])) {",
        "\t\tOk(v) => v",
        '\t\tErr(_) => ""',
        "\t}",
        "}",
        "",
        "unescape_json_str : Str -> Str",
        "unescape_json_str = |s| {",
        "\tbytes = Str.to_utf8(s)",
        "\tgo = |idx, acc|",
        "\t\tmatch List.get(bytes, idx) {",
        "\t\t\tErr(_) => acc",
        "\t\t\tOk(b) =>",
        "\t\t\t\tif b == 92 {",
        "\t\t\t\t\tmatch List.get(bytes, idx + 1) {",
        "\t\t\t\t\t\tErr(_) => List.append(acc, b)",
        "\t\t\t\t\t\tOk(next) =>",
        "\t\t\t\t\t\t\tmatch next {",
        "\t\t\t\t\t\t\t\t110 => go(idx + 2, List.append(acc, 10))",
        "\t\t\t\t\t\t\t\t114 => go(idx + 2, List.append(acc, 13))",
        "\t\t\t\t\t\t\t\t116 => go(idx + 2, List.append(acc, 9))",
        "\t\t\t\t\t\t\t\t34 => go(idx + 2, List.append(acc, 34))",
        "\t\t\t\t\t\t\t\t92 => go(idx + 2, List.append(acc, 92))",
        "\t\t\t\t\t\t\t\t47 => go(idx + 2, List.append(acc, 47))",
        "\t\t\t\t\t\t\t\t_ => go(idx + 2, List.append(acc, next))",
        "\t\t\t\t\t\t\t}",
        "\t\t\t\t\t}",
        "\t\t\t\t} else {",
        "\t\t\t\t\tgo(idx + 1, List.append(acc, b))",
        "\t\t\t\t}",
        "\t\t}",
        "\tmatch Str.from_utf8(go(0, [])) {",
        "\t\tOk(v) => v",
        "\t\tErr(_) => s",
        "\t}",
        "}",
        "",
        "parse_u64 : Str -> U64",
        "parse_u64 = |s|",
        "\tmatch U64.from_str(s) {",
        "\t\tOk(n) => n",
        "\t\tErr(_) => 0",
        "\t}",
        "",
    ]
    return "\n".join(lines)


def render_main_roc(spec: CompiledSpec) -> str:
    work_states = [s for s in spec.states.values() if s.kind == "work"]
    lines: list[str] = [
        '## GENERATED BY codegen.py FROM workflow.toml — DO NOT EDIT.',
        'app [main!] { pf: platform "../platform/main.roc" }',
        "",
        "import pf.Io",
        "import pf.Workdir",
        "import Generated",
        "import Loop",
        "",
        "## Generated exhaustive dispatch across every `work` state in `Generated.WorkState`.",
        "## Deleting any branch here is a hard compile error in Roc (`non exhaustive match`).",
        "dispatch! : Generated.WorkState, Workdir => Try(Generated.AnyState, _)",
        "dispatch! = |state, wd|",
        "\tmatch state {",
    ]
    for st in work_states:
        handler = f"Loop.on_{to_snake(st.name)}!"
        lines.append(f"\t\t{st.tag}(p) =>")
        lines.append(f"\t\t\tmatch {handler}(p, wd)? {{")
        for tgt in st.allowed:
            ttag = spec.states[tgt].tag
            lines.append(f"\t\t\t\t{ttag}(x) => Ok({ttag}(x))")
        lines.append("\t\t\t}")
    lines += [
        "\t}",
        "",
        "main! = |wd| {",
        "\traw = Io.read_stdin!({})",
        "\tact = match Generated.decode_activation(raw) {",
        "\t\tOk(a) => a",
        "\t\tErr(e) => {",
        '\t\t\tIo.stderr_line!("decode error: ${Str.inspect(e)}")',
        "\t\t\treturn Err(Exit(2))",
        "\t\t}",
        "\t}",
        "\tnext = match dispatch!(act.state, wd) {",
        "\t\tOk(n) => n",
        "\t\tErr(e) => {",
        '\t\t\tIo.stderr_line!("handler error: ${Str.inspect(e)}")',
        "\t\t\treturn Err(Exit(1))",
        "\t\t}",
        "\t}",
        "\tIo.stdout_line!(Generated.encode_state(next))",
        "\tOk({})",
        "}",
        "",
    ]
    return "\n".join(lines)


def generate(workflow_dir: Path, check_only: bool = False) -> CompiledSpec:
    wf_toml = workflow_dir / "workflow.toml"
    ro_toml = workflow_dir / "roster.toml"
    spec = load_and_validate(wf_toml, ro_toml)

    gen_roc = render_generated_roc(spec)
    main_roc = render_main_roc(spec)

    targets = [
        (workflow_dir / "Generated.roc", gen_roc),
        (workflow_dir / "main.roc", main_roc),
    ]
    if check_only:
        stale = []
        for path, expected in targets:
            if not path.exists() or path.read_text(encoding="utf-8") != expected:
                stale.append(str(path))
        if stale:
            raise ValidationError(f"Generated Roc files are out of date: {', '.join(stale)}")
        return spec

    for path, content in targets:
        if not path.exists() or path.read_text(encoding="utf-8") != content:
            path.write_text(content, encoding="utf-8")
    return spec


def describe_spec(spec: CompiledSpec, as_json: bool = False) -> str:
    if as_json:
        return json.dumps(
            {
                "workflow_id": spec.workflow_id,
                "workflow_digest": spec.workflow_digest,
                "entry": spec.entry,
                "states": {
                    k: {
                        "kind": s.kind,
                        "group": s.group,
                        "allowed": list(s.allowed),
                        "disposition": s.disposition,
                        "payload": dict(s.payload),
                    }
                    for k, s in spec.states.items()
                },
                "seats": {
                    k: {
                        "role": s.role,
                        "provider": s.provider,
                        "model": s.model,
                        "options": list(s.options),
                    }
                    for k, s in spec.seats.items()
                },
                "skills": {
                    k: {"sha256": sk.sha256, "path": str(sk.path)}
                    for k, sk in spec.skills.items()
                },
            },
            indent=2,
        )

    out = [
        f"Workflow: {spec.workflow_id} ({spec.workflow_digest})",
        f"Entry:    {spec.entry}",
        "",
        "States:",
    ]
    for s in spec.states.values():
        arrows = " -> " + ", ".join(s.allowed) if s.allowed else f" [{s.disposition}]"
        out.append(f"  {s.name:18s} ({s.kind:8s} | {s.group:16s}){arrows}")
    out += ["", "Seats (from roster.toml):"]
    for seat in spec.seats.values():
        opts = f" ({', '.join(seat.options)})" if seat.options else ""
        out.append(f"  {seat.name:20s} -> {seat.provider} / {seat.model}{opts}")
    out += ["", "Project-owned skills (pinned into workflow_digest):"]
    for sk in spec.skills.values():
        out.append(f"  {sk.name:20s} sha256:{sk.sha256[:16]}  ({sk.path})")
    return "\n".join(out)


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate workflow.toml and generate Roc bindings.")
    parser.add_argument(
        "--workflow-dir",
        type=Path,
        default=Path(__file__).resolve().parent / "workflow",
        help="Path to workflow directory containing workflow.toml and roster.toml",
    )
    parser.add_argument("--check", action="store_true", help="Fail if Generated.roc or main.roc are stale")
    parser.add_argument("--describe", action="store_true", help="Print compiled graph, seats, and skills")
    parser.add_argument("--json", action="store_true", help="Output --describe as JSON")
    args = parser.parse_args()

    try:
        spec = generate(args.workflow_dir, check_only=args.check or args.describe)
    except ValidationError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)

    if args.describe:
        print(describe_spec(spec, as_json=args.json))
    else:
        mode = "verified up-to-date" if args.check else "generated"
        print(
            f"[codegen] {mode}: {len(spec.states)} states, {len(spec.seats)} seats, "
            f"{len(spec.skills)} skills, digest={spec.workflow_digest}"
        )


if __name__ == "__main__":
    main()
