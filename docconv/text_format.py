"""text_format.py - turns formatted text runs into readable plain text.

A run marked superscript or subscript keeps its plain characters
("2"); the block's plain text shows them the way a reader expects:
x², a₂, 10³. When Unicode has no small form for a character, the text
is written with a marker instead: x^(n+1), a_(ij).
"""

import dataclasses

from .model import Run

_SUPERSCRIPT = str.maketrans(
    "0123456789+-−=()abcdefghijklmnoprstuvwxyz",
    "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻⁼⁽⁾ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻ")
_SUBSCRIPT = str.maketrans("0123456789+-−=()aehijklmnoprstuvx",
                           "₀₁₂₃₄₅₆₇₈₉₊₋₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ")

# Marks that already look raised, such as ® or a footnote star, need no change.
_ALREADY_RAISED = set("®™©*†‡§°′″'\"")


def display_text(run: Run) -> str:
    """A run's text as it should read in plain text: x², a₂."""
    if not (run.superscript or run.subscript):
        return run.text
    core = run.text.strip()
    if not core:
        return run.text
    if run.superscript and set(core) <= _ALREADY_RAISED:
        shown = core
    else:
        table, marker = (_SUPERSCRIPT, "^") if run.superscript else (_SUBSCRIPT, "_")
        converted = core.translate(table)
        if all(a != b or a.isspace() for a, b in zip(core, converted)):
            shown = converted
        else:
            shown = f"{marker}{core}" if len(core) == 1 else f"{marker}({core})"
    # Keep any spaces around the raised or lowered text.
    start = run.text[:len(run.text) - len(run.text.lstrip())]
    end = run.text[len(run.text.rstrip()):]
    return f"{start}{shown}{end}"


def plain_text(runs: list[Run]) -> str:
    return "".join(display_text(run) for run in runs).strip()


def merge_runs(runs: list[Run]) -> list[Run]:
    """Join neighbouring runs that share the same formatting."""
    def key(run: Run):
        return (run.bold, run.italic, run.code, run.link, run.superscript, run.subscript)

    merged: list[Run] = []
    for run in runs:
        if not run.text:
            continue
        if merged and key(merged[-1]) == key(run):
            merged[-1] = dataclasses.replace(merged[-1], text=merged[-1].text + run.text)
        else:
            merged.append(run)
    return merged
