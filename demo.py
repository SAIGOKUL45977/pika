"""Illustrate delivery for internship links, without network or disk writes."""
from dataclasses import dataclass

@dataclass(frozen=True)
class Result:
    candidates: tuple
    attempts: tuple
    history: frozenset

def decide(links, seen, *, preview=True, slack=False, telegram=False):
    old = frozenset(seen)
    fresh = tuple(dict.fromkeys(link for link in links if link not in old))
    if preview or not fresh:
        return Result(fresh, (), old)
    attempts = ('Slack',) if slack else ('Slack', 'Telegram')
    return Result(fresh, attempts, old.union(fresh) if slack or telegram else old)

