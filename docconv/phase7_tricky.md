# Safety & formatting test

This file is made up. It checks that DocConv shows text **exactly** as written
and never runs code.

<script>alert("This must never run")</script>

A link that is safe: [Indian Medical Association](https://www.ima-india.org).
A link that is not: [click me](javascript:alert(1)).
Inline tag: <b onclick="alert(2)">bold?</b> and an ampersand &amp; entity.

Dose: **Tab. Paracetamol (500 mg)** twice daily; *note:* take after food.
Use `code with * stars` and a pipe | character.

## A numbered list with a nested bullet

1. First
2. Second
   - Nested bullet
     with a second line

| Test | Result | Note |
|------|--------|------|
| Hb | 11.2 | a \| b |
| FBS | 142 | *high* |

> A quoted line with **bold**.

```python
print("<not html>")
```

# A heading ending with C#
