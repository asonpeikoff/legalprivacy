"""Cover topics: hide one topic you really search for among ordinary searches about it and its neighbours.

Why: if you search for one sensitive thing (a medical worry, a legal problem, a visa), random noise on other subjects
does not hide it. Anyone looking for that topic in your searches still finds your real ones, because the noise never
touches it. Query-obfuscation research (TrackMeNot and the studies of it) found the same thing from the other side: a
classifier separates noise from real searches when the noise sits in different subjects than the person does. So here
you name a few topics, and a share of the searches are about them and the subjects next to them, written the way real
people write such searches, in runs of related searches like a person's. Your own searches on the topic then sit among
many others, and the topic itself says little about you.

The topics live only in your settings file on this computer; nothing about them is sent anywhere except the searches
themselves. Searches that would trip the content safety rules (safety.safe_query) are never made, so a topic made of
such words is skipped and the dashboard says so.
"""
from __future__ import annotations

import random
import re

from .narrative import follow_ups, tokens
from .safety import safe_query

MAX_TOPICS = 10
DEFAULT_SHARE = 0.15
# How a person writes about a topic they are looking into (lower case, short, often a question).
_PATTERNS = ["{t}", "{t}", "{t} symptoms", "{t} cost", "{t} near me", "{t} reddit", "how long does {t} take",
             "what is {t}", "{t} options", "{t} requirements", "{t} experience", "is {t} common", "{t} explained",
             "{t} questions to ask", "{t} vs", "best {t}", "{t} forum", "{t} tips", "how to prepare for {t}"]


def clean_topics(raw) -> tuple[list[str], list[str]]:
    """(usable topics, skipped ones). Raw may be a list or newline/comma separated text."""
    if isinstance(raw, str):
        raw = re.split(r"[\n,]+", raw)
    ok, skipped = [], []
    for t in raw or []:
        t = " ".join(str(t).split()).lower()[:60]
        if not t or t in ok:
            continue
        (ok if safe_query(t) else skipped).append(t)
    return ok[:MAX_TOPICS], skipped


class CoverTopics:
    """Searches about the cover topics and their neighbours.

    `pools` is a list of real people's searches (the dataset, live and theme pools of queries.QuerySource); those that
    share a word with a topic are its real neighbours and are used most."""

    def __init__(self, rng: random.Random, topics, pools: list[str] | None = None):
        self.rng = rng
        self.topics, self.skipped = clean_topics(topics)
        self.neighbours: dict[str, list[str]] = {}
        for t in self.topics:
            words = tokens(t)
            self.neighbours[t] = [q for q in (pools or []) if words & tokens(q) and len(q.split()) <= 9
                                  and safe_query(q)][:400]

    def __bool__(self) -> bool:
        return bool(self.topics)

    def query(self) -> str | None:
        if not self.topics:
            return None
        t = self.rng.choice(self.topics)
        near = self.neighbours.get(t) or []
        r = self.rng.random()
        for _ in range(4):
            if near and r < 0.45:
                q = self.rng.choice(near)                       # a real person's search next to the topic
            elif r < 0.85:
                q = self.rng.choice(_PATTERNS).format(t=t)      # the topic, written as people write it
            else:
                ups = follow_ups(self.rng, t)                   # one step on from it
                q = ups[0] if ups else t
            if safe_query(q):
                return q
            r = self.rng.random()
        return t
