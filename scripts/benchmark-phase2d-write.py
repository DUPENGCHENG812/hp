"""Stress the production queue, CSV rotation and Parquet verification with synthetic frames."""

import argparse
import json
from datetime import UTC, datetime, timedelta
from math import sin
from pathlib import Path
from shutil import disk_usage
from tempfile import TemporaryDirectory
from time import monotonic, process_time, sleep

from hp_atp.core.diagnostics import resident_bytes
from hp_atp.storage.archive import Archive, analytics, utc
from hp_atp.storage.archive_query import HistoryFilter, query_plan
from hp_atp.storage.archive_writer import DEFAULT_PROJECT, ArchiveWriter, Rotation

BASE = datetime(2026, 1, 1, 23, 58, 39, tzinfo=UTC)


def measure(output, seconds, counts, periods, rotation):
    results = []
    for channels in counts:
        for period in periods:
            with TemporaryDirectory(prefix="thermolab-write-matrix-") as folder:
                root = Path(folder)
                maximum = seconds * 1000 // period * channels * 512
                if disk_usage(root).free < maximum + 256 * 1024**2:
                    raise OSError(f"Estimated staging reserve exceeds current disk capacity: {maximum:,} bytes")
                wall_start, cpu_start = monotonic(), process_time()
                writer = ArchiveWriter(root, DEFAULT_PROJECT, {"name": "Synthetic archive writer matrix"},
                                       "SIMULATION", BASE, rotation=rotation)
                count, memory = 0, []
                for step in range(seconds * 1000 // period):
                    while writer.queue.qsize() > 96:
                        writer.check()
                        sleep(.005)
                    when = BASE + timedelta(milliseconds=period * step)
                    if step == seconds * 500 // period:
                        writer.submit("condition", when, {"name": "second"})
                        writer.submit("config", when, {"formula_version": 2})
                    batch = []
                    for channel in range(channels):
                        identity = step * channels + channel
                        if step % (1 + channel % 4) or identity % 863 < 2:
                            continue
                        value = sin(identity * .0347) * 6 + 285 + channel / 7
                        valid = identity % 173 != 0
                        batch.append({
                            "kind": "raw", "sample_id": f"matrix:{identity}", "observed_at": utc(when),
                            "received_at": utc(when), "time_basis": "pc_receive", "device_id": f"synthetic_{channel % 4}",
                            "measurement_id": f"point_{channel}", "channel": str(channel), "source": "SIMULATED",
                            "raw_value": value - 273.15 if valid else None, "raw_unit": "degC",
                            "value_si": value if valid else None, "unit_si": "K", "valid": valid,
                            "reason": None if valid else "synthetic_invalid",
                        })
                    count += len(batch)
                    writer.submit("rows", when, batch)
                    if step % 100 == 0:
                        memory.append(resident_bytes() / 2**20)
                submitted = monotonic()
                run_id = writer.finish(BASE + timedelta(seconds=seconds)).result(120)
                archive = Archive(root)
                files = query_plan(archive, HistoryFilter(run_ids=(run_id,), kinds=("raw",)))[0]
                with analytics() as db:
                    actual, distinct = db.execute("SELECT count(*), count(DISTINCT sample_id) FROM read_parquet(?)",
                                                  [files]).fetchone()
                assert count == actual == distinct
                segments = archive.list("segments", run_id=run_id)
                assert all(item["status"] == "verified" for item in segments)
                assert len(archive.list("configs", run_id=run_id)) == 2
                results.append({
                    "channels": channels, "base_period_ms": period, "rows": actual, "segments": len(segments),
                    "traffic_seconds": seconds, "elapsed_s": monotonic() - wall_start,
                    "close_verify_s": monotonic() - submitted, "cpu_s": process_time() - cpu_start,
                    "rss_mib_max": max(memory), "queue_peak": writer.peak,
                    "staging_bytes": sum(item["csv_bytes"] for item in segments),
                    "parquet_bytes": sum(item["bytes"] for item in segments),
                })
                print(json.dumps(results[-1]), flush=True)
    output.write_text(json.dumps(results, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--seconds", type=int, default=195)
    parser.add_argument("--channels", type=int, choices=(16, 32, 64, 128), action="append")
    parser.add_argument("--period", type=int, choices=(500, 1000), action="append")
    parser.add_argument("--rotation-seconds", type=int, default=60)
    parser.add_argument("--rotation-mib", type=int, default=4)
    options = parser.parse_args()
    measure(options.report, options.seconds, options.channels or (16, 32, 64, 128), options.period or (500, 1000),
            Rotation(seconds=options.rotation_seconds, bytes=options.rotation_mib * 1024**2))
