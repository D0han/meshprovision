"""What mesh learns about nodes by itself: which observed facts may update the database.

:mod:`~meshprovision.learn.decide` judges one observation against a row,
:mod:`~meshprovision.learn.sources` turns what loranet and lorastats say into one, and
:mod:`~meshprovision.learn.journal` keeps what was written, when and from where. The database is
written by :mod:`meshprovision.cli.recording` alone.
"""
