![Pika banner](banner.png)

# Pika · A weekly briefing for students

I built Pika to answer three questions each week. Where could I apply? What should I read? What could I build next?

Pika is a personal, AI-assisted Python workflow. It collects opportunities, filters repeated links and flags missing information. I check the original sources and make the final decisions.

**This repository is a public showcase.** It includes architecture diagrams and an offline Python demo of delivery and duplicate handling. The scheduled workflow, personal filters, credentials and delivery history stay private. Cloning this repository won’t start a briefing or send a message.

## Try the demo in under a minute

With Python 3.10 or later, open a terminal in the folder containing [demo.py](demo.py). No API keys, network calls or extra packages are needed.

```bash
python -B -m unittest -v test_demo.py
```

On Windows, use `py` if `python` is unavailable. Expect **four tests** and **OK**. The demo is a function, so running the file alone produces no output.

**What if a notification fails?** Suppose a new internship appears twice. The demo keeps one copy. If neither channel confirms delivery, it leaves the link eligible for another attempt.

```python
from demo import decide

links = ["internship-42", "internship-42"]
first = decide(links, set(), preview=False)
assert not first.history

retry = decide(links, first.history, preview=False, telegram=True)
assert retry.attempts == ("Slack", "Telegram")
assert retry.history == {"internship-42"}
assert not decide(links, retry.history).candidates
```

The flags simulate acknowledgments. A preview never changes history. A Slack confirmation skips Telegram. The [tests](test_demo.py) cover these decisions.

## What the private workflow does

| Briefing | What I look for |
| --- | --- |
| Internships | Relevant roles, with Groq helping assess selected listings |
| Hackathons | Events worth checking and missing registration details |
| Scholarships | Eligibility evidence and questions to verify before applying |
| AI news | Developments worth reading at the original source |
| GitHub Trending | Repositories to explore and learn from |
| Project guide | A practical coding project, starter files and a Word guide |

![Current workflow separating scheduled delivery from private previews](architecture/current.png)

GitHub Actions targets Sunday at 7:30 AM IST. Python handles filtering, validation and delivery tracking. Gemini can draft project guides, with Groq available for recovery. If generation fails, Pika can use a reviewed guide for a supported week. A silent preview leaves weekly history unchanged.

## What I observed in December 2026

- **December 19, private preview.** Pika collected 59 internship listings, assessed 10 and flagged eight for closer review. Only two of five scholarship listing checks succeeded. A missing result can mean incomplete coverage.
- **December 20, scheduled run.** All six reports reached Slack about six hours later than planned. Gemini failed twice, so the project document used a reviewed guide.
- **December 21, isolated Week 5 test.** Both Gemini models returned service errors. Groq produced code with an undeclared dependency. The validator rejected it. The reviewed backup passed document and compilation checks.

These are individual observations. Timing, source coverage and fresh AI generation vary. I verify eligibility and deadlines before applying.

## Next steps

Improve coverage, resolve conflicting project instructions and test recovery when generated code fails validation. The diagram below shows a proposed approach to checking an additional source when results are sparse.

![Proposed adaptive discovery workflow, planned for future work](architecture/future.png)

Built by [Gokul Attaluri](https://github.com/SAIGOKUL45977) · [MIT license](LICENSE) for this showcase. External materials retain their own terms.
