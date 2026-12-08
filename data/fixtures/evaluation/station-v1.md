# Rivermark station manual v1

Original fictional procedures for evaluation candidate preparation.

## Queue

The queue receives batches at 06:00 UTC. It permits 12 pending batches per station.

## Retries

Transport failures allow two retries. The first delay is 15 seconds.

## Receipts

The receipt identifier field is batch_tag. Receipts are kept for seven days.

## Calibration

Run CAL_SAFE before starting a calibration. The warmup is five minutes.

## Exports

The report envelope format is NDJSON. The daily export caps at 300 rows.

## Handover

The outgoing shift records a handover in the blue log. A floor lead signs it.

## Alerts

A missed sample raises GAP_OLD. The console marks it yellow.

## Storage

Store spare capsules in bin S4. The cap is 24 capsules per bin.

## Sampling

Acquire observations every 30 seconds. An observation has four measurements.

## Maintenance

Routine maintenance starts on Tuesday. Take the recorder offline first.

## Clock

Synchronize each station against beacon T2. Report drift above 90 milliseconds.

## Witness

The second operator records the witness mark in field witness_a. Use a pencil.

## Throughput

A staffed line can process nine trays per hour. Hold extra trays in lane L1.

## Return

Accept returned probes only in a gray sleeve. Remove the shipping tag on intake.

## Closeout

To close a station, use STOP_1 after sealing the carton. The ledger stays open.
