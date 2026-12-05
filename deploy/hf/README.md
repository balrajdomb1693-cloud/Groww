---
title: Groww MF Facts-Only FAQ
emoji: 🌿
colorFrom: green
colorTo: gray
sdk: docker
app_port: 7860
pinned: false
---

# Groww MF Facts-Only FAQ

A facts-only assistant for five HDFC Mutual Fund pages on Groww. It answers
questions about expense ratio, exit load, minimum SIP, ELSS lock-in, riskometer,
benchmark, and statement details with exactly one official citation. It refuses
investment advice and never shows returns, rankings, or recommendations.

The Next.js UI and FastAPI backend run in one container. The Chroma index and
the MiniLM embedding model are built into the image, so cold starts are fast.

`GROQ_API_KEY` and `GROQ_MODEL` are provided as Space secrets. Without a key the
API falls back to deterministic extractive answers.
