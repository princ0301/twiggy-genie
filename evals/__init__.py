"""Reproducible, isolated evaluation infrastructure for Twiggy Genie.

The package is deliberately separate from :mod:`backend`: it may call the
public HTTP contracts, but it does not import commerce policy to decide what a
case should mean.  Production code never imports this package.
"""

from evals.dataset import DatasetBundle, IndependentOracle, IntentRecord, load_dataset

__all__ = ["DatasetBundle", "IntentRecord", "IndependentOracle", "load_dataset"]
