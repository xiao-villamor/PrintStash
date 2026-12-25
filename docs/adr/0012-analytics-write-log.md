# Bound the analytics write log by its records

DuckDB appends every commit to a write-ahead log and later folds that log into the database file with a checkpoint. A checkpoint rewrites megabytes. Opening the file replays the log before the first read. Folding too often wears the disk of a server that samples its printers all day. Folding too rarely makes Home wait after a crash.

## Count records, not bytes

The [vault settings](../../backend/app/modules/analytics/duckdb_projection.py) fold the log after `REPLAYED_RECORDS_LIMIT` records. Replaying telemetry costs time per commit, whatever its size. One printer writes a few kilobytes per sample, so a limit in bytes would let hundreds of samples accumulate. A bulk write of the same size replays much faster.

`checkpoint_threshold` alone cannot hold the log short. DuckDB compares it with an estimate that charges a commit for each indexed table it changes. One telemetry sample changes five of them, so a low threshold folds a nearly empty log after every sample. The threshold stays at 16 MiB to bound bulk writes, which carry many rows in few records.

Both limits belong to DuckDB, which checks them on every commit. Telemetry, print facts, rebuilds and restores need no checkpoint of their own. `wal_autocheckpoint_entries` first appeared in DuckDB 1.5, which is why the requirement starts there.

## Let an open transaction finish

DuckDB can postpone the checkpoint while another transaction is open. The log then grows until that transaction ends, and the next commit folds it. Analytics reads are short, so this needs no limit of its own.

## Keep reading when a checkpoint fails

DuckDB invalidates the connection when a checkpoint cannot write, for example on a full disk. No later commit succeeds on that connection, so the log stops growing. Committed rows stay in the log. Opening the file also folds a log left by an earlier run. If that fails, the vault opens the file again without folding it, so Statistics stays readable.

The [write log tests](../../backend/tests/integration/modules/analytics/test_duckdb_projection.py) cover both limits, an open reader and a full disk.
