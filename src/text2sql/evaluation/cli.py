"""CLI for local fixture provisioning, validation and offline evaluation."""

import argparse
import sys
from collections.abc import Sequence

import yaml
from sqlalchemy.exc import SQLAlchemyError

from text2sql.core.config import get_settings
from text2sql.core.errors import AppError
from text2sql.db.system import session_scope
from text2sql.evaluation.dataset import DEFAULT_DIR, load_dataset
from text2sql.evaluation.distractors import build_distractors
from text2sql.evaluation.predictors.agent import AgentPredictor
from text2sql.evaluation.predictors.base import Predictor
from text2sql.evaluation.predictors.gold_ir import GoldIrPredictor
from text2sql.evaluation.report import REPORT_DIR, write_report
from text2sql.evaluation.runner import run
from text2sql.evaluation.synthetic.seed import seed
from text2sql.metadata.catalog.repository import latest_snapshot_id, load_snapshot
from text2sql.observability.trace_context import new_trace_id, reset_trace_id, set_trace_id


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m text2sql.evaluation")
    sub = parser.add_subparsers(dest="command", required=True)
    provision = sub.add_parser("seed", help="Rebuild local synthetic demo data")
    evaluate = sub.add_parser("run")
    for cmd in (provision, evaluate):
        cmd.add_argument("--target", choices=("mysql57", "mysql80"), required=True)
    provision.add_argument("--admin-url")
    validate = sub.add_parser("validate-dataset")
    for cmd in (evaluate, validate):
        cmd.add_argument("--allow-partial", action="store_true")
    evaluate.add_argument("--predictor", choices=("gold_sql", "gold_ir", "agent"), required=True)
    evaluate.add_argument("--release", default="active")
    evaluate.add_argument("--questions")
    evaluate.add_argument("--distractors", type=int, default=0)
    sub.add_parser("report").add_argument("run_id", type=int)
    scale = sub.add_parser("distractors").add_subparsers(required=True).add_parser("build")
    scale.add_argument("--count", type=int, required=True)
    scale.add_argument("--seed", type=int, default=7)
    return parser


def _dispatch(args: argparse.Namespace) -> None:
    if args.command == "seed":
        data = seed(args.target, args.admin_url)
        print(f"{args.target}: {len(data)} tables, {sum(n for n, _ in data.values())} rows")
    elif args.command == "validate-dataset":
        with session_scope() as session:
            sid = latest_snapshot_id(session, get_settings().datasource_id)
            if sid is None:
                raise ValueError("run metadata sync first")
            snap = load_snapshot(session, sid)
        dataset = load_dataset(
            tables=[t.name for t in snap.tables], allow_partial=args.allow_partial
        )
        print(f"{len(dataset.questions)} questions, sha256={dataset.digest}")
    elif args.command == "distractors":
        with session_scope() as session:
            rid = build_distractors(session, count=args.count, seed=args.seed)
        print(f"release_id={rid}")
    elif args.command == "report":
        criteria = yaml.safe_load((DEFAULT_DIR / "criteria.yaml").read_text(encoding="utf-8"))
        print(write_report(args.run_id, REPORT_DIR, criteria["scale"]))
    else:
        predictors: dict[str, Predictor] = {"gold_ir": GoldIrPredictor(), "agent": AgentPredictor()}
        result = run(
            target=args.target,
            predictor=predictors.get(args.predictor),
            release_id=None if args.release == "active" else int(args.release),
            questions=args.questions.split(",") if args.questions is not None else None,
            allow_partial=args.allow_partial,
            distractors=args.distractors,
        )
        print(
            f"run={result.id} status={result.status} verdict={result.verdict} "
            f"accuracy={result.summary['execution_accuracy']} report={REPORT_DIR / str(result.id)}"
        )


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    token = set_trace_id(new_trace_id())
    try:
        _dispatch(args)
        return 0
    except (AppError, ValueError, OSError, SQLAlchemyError, yaml.YAMLError) as exc:
        message = str(exc) if isinstance(exc, (AppError, ValueError)) else type(exc).__name__
        print(message, file=sys.stderr)
        return 1
    finally:
        reset_trace_id(token)
