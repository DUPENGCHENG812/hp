"""Re-evaluate a saved sensor formula into a separate, reproducible result."""

import csv
import os
from dataclasses import replace
from datetime import UTC
from uuid import uuid4

from hp_atp.models.circuit_analysis import Formula, sensor_variable
from hp_atp.storage.archive import digest, publish, utc
from hp_atp.storage.archive_query import Cancellation, HistoryFilter, attach_query, filter_document


def recalculate_formula(archive, run_id, config_id, formula_key, selection=None, *, cancel=None):
    run = archive.get("runs", run_id)
    config = archive.get("configs", config_id)
    if config["run_id"] != run_id:
        raise ValueError("The selected configuration belongs to a different experiment")
    registry = config["values"].get("registry") or {}
    definitions = [item for item in registry.get("analysis", {}).get("formulas", ()) if item["key"] == formula_key]
    if len(definitions) != 1:
        raise ValueError("Formula not found in the archived configuration")
    formula = Formula(**definitions[0])
    known = {sensor_variable(item["id"]): item["id"] for item in registry.get("items", ())}
    if not formula.names or not formula.names <= known.keys():
        raise ValueError("Offline replay supports archived formulas with direct measurement inputs")
    bindings = {key: known[key] for key in sorted(formula.names)}
    scope = replace(selection or HistoryFilter(), run_ids=(run_id,), config_ids=(config_id,),
                    measurements=tuple(bindings.values()), kinds=("raw",), valid=None)
    token = cancel or Cancellation()
    identifier = str(uuid4())
    path = archive.run_path(run) / "results" / (identifier + ".parquet")
    output = archive.path(path)
    output.parent.mkdir(exist_ok=True, parents=True)
    temporary = output.with_suffix(".part")
    spool = output.with_suffix(".csv.part")
    count = valid_count = 0

    try:
        with token.database() as db:
            source, args = attach_query(db, archive, scope)
            aggregate, channel_args = [], []
            for channel in bindings.values():
                predicate = "FILTER (WHERE measurement_id = ?)"
                aggregate.extend((f"arg_max(CASE WHEN valid THEN value_si END, sequence) {predicate}",
                                  f"arg_max(sample_id, sequence) {predicate}",
                                  f"arg_max(valid, sequence) {predicate}"))
                channel_args.extend((channel, channel, channel))
            cursor = db.execute(
                f"""SELECT observed_at, condition_id, {', '.join(aggregate)}
                    {source} GROUP BY observed_at, condition_id ORDER BY observed_at, condition_id""",
                [*channel_args, *args],
            )
            header = ["observed_at", "condition_id", "value_si", "valid", "reason"]
            header.extend(f"input_{index + 1}_sample_id" for index in range(len(bindings)))
            with spool.open("x", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(header)
                while rows := cursor.fetchmany(2048):
                    token.check()
                    for observed, condition, *values in rows:
                        inputs = dict(zip(bindings, values[::3], strict=True))
                        sample_ids = values[1::3]
                        if any(value is None for value in inputs.values()) or not all(values[2::3]):
                            value, reason = None, "missing_or_invalid_exact_time_input"
                        else:
                            try:
                                value, reason = formula.evaluate(inputs), None
                            except (ValueError, ArithmeticError):
                                value, reason = None, "formula_error"
                        writer.writerow([utc(observed.replace(tzinfo=UTC)), condition, value, reason is None, reason,
                                         *sample_ids])
                        count += 1
                        valid_count += int(reason is None)
            token.check()
            db.execute("COPY (SELECT * FROM read_csv(?, auto_detect=false, header=true, columns = "
                       + "{'observed_at': 'TIMESTAMP', 'condition_id': 'VARCHAR', 'value_si': 'DOUBLE', "
                       + "'valid': 'BOOLEAN', 'reason': 'VARCHAR'"
                       + "".join(f", 'input_{i + 1}_sample_id': 'VARCHAR'" for i in range(len(bindings)))
                       + "})) TO ? (FORMAT PARQUET, COMPRESSION ZSTD)", [str(temporary), str(spool)])
            after = db.execute("SELECT count(*), count(*) FILTER (WHERE valid) FROM read_parquet(?)",
                               [str(temporary)]).fetchone()
            if after != (count, valid_count):
                raise OSError("Recalculation output verification failed")
            token.check()
        with temporary.open("r+b") as stream:
            os.fsync(stream.fileno())
        publish(temporary, output)
        return archive.save("results", {
            "id": identifier, "run_id": run_id, "created": utc(), "path": path.as_posix(),
            "settings": {"algorithm": "exact_timestamp", "config_id": config_id, "formula": definitions[0],
                         "inputs": bindings, "filter": filter_document(scope), "rows": count,
                         "valid_rows": valid_count, "sha256": digest(output)},
        })
    finally:
        spool.unlink(missing_ok=True)
        temporary.unlink(missing_ok=True)
