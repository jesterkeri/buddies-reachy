# Buddies

Your AI dev team: five specialized agents that run entirely on [0G](https://0g.ai) compute.

Buddies is an AI-native multi-agent companion for builders. Five agents work together, every reply is real 0G inference, and every call is recorded on a live 0G ledger you can inspect. Memory and session history persist on 0G storage, so the team remembers your past work.

**Live demo:** https://buddies-reachy.vercel.app

## The team

- **Buddy** greets you, voices the team, and keeps you on track.
- **Chief** routes each question to the right specialist.
- **Hawk** reviews code and flags security issues.
- **Radar** watches your dependencies and surfaces new advisories.
- **Bounty Hunter** finds live hackathons and opportunities that fit your stack.

## Built on 0G

- **Inference:** every agent runs on 0G compute. Inference is bundled, there is no bring-your-own-key step.
- **Verifiable receipts:** a live 0G ledger records every call (agent, model, latency), so there is no fake data and no hidden cost.
- **Persistence:** sessions and memory are encrypted and stored over 0G storage.

## Connect your repo

Connect a GitHub repository and the agents learn your stack. You get a dev-news feed and OSV security alerts tuned to the dependencies you actually use. Your access token stays in your browser.

## Stack

- Frontend: React 19 + Vite + Tailwind
- Backend: Python FastAPI (async), all agents on 0G compute
- Storage: a Node sidecar over 0G storage
- Auth: sign in with your 0G wallet, or try the no-wallet demo

## Run locally

```bash
# backend (needs 0G compute credentials, see .env.example)
python backend/api.py            # serves :3000 + :3001

# frontend
cd frontend && npm install && npm run dev
```

## License

MIT. See [LICENSE](LICENSE).
