# Rivermark station manual v2

Original fictional procedures for evaluation candidate preparation.

## Queue

The queue receives batches at 07:00 UTC. It permits 18 pending batches per station.

## Retries

Transport failures allow three retries. The first delay is 20 seconds.

## Receipts

The receipt identifier field is intake_tag. Receipts are kept for 14 days.

## Calibration

Run CAL_SAFE before starting a calibration. The warmup is eight minutes.

## Exports

The report envelope format is CSV. The daily export caps at 600 rows.

## Handover

The outgoing shift records a handover in the amber log. A station lead signs it.

## Alerts

A missed sample raises GAP_NEW. The console marks it orange.

## Storage

Store spare capsules in bin S8. The cap is 28 capsules per bin.

## Sampling

Acquire observations every 45 seconds. An observation has six measurements.

## Maintenance

Routine maintenance starts on Thursday. Switch the recorder to drain mode first.

## Clock

Synchronize each station against beacon T5. Report drift above 60 milliseconds.

## Witness

The second operator records the witness mark in field witness_b. Use black ink.

## Throughput

A staffed line can process 11 trays per hour. Hold extra trays in lane L3.

## Return

Accept returned probes only in a green sleeve. Leave the shipping tag on until inspection ends.

## Closeout

To close a station, use STOP_2 after sealing the carton and checking the witness mark. The ledger closes.
