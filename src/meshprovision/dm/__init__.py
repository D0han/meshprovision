"""Replies to the nightly fork's admin commands, which are sent as private messages.

A node running the fork answers ``!ver``, ``!ota``, ``!directs`` and
``!help`` with text whose format is documented nowhere. So the text itself
is what is kept (:mod:`meshprovision.dm.store`), reading it comes second
(:mod:`meshprovision.dm.parse`), and a copy to share has its ids and known
names replaced (:mod:`meshprovision.dm.anonymise`). Nothing here sends or
receives anything.
"""
