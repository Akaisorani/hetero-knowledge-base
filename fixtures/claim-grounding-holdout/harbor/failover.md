# HarborRelay receipt failover

The recovery contract is replay-on-stale-generation. Compare the receipt generation
with the published policy generation. A receipt is accepted only when the two
generations match. The replay returns to the sender with the original receipt.

To confirm a regression test, inspect its assertions for both the stale generation
and the returned replay action.
