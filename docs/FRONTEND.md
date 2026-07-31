# Frontend

Next.js 16 (App Router) + React + TypeScript + Tailwind CSS.
Source lives in [`frontend/src/app/`](../frontend/src/app/).

```bash
cd frontend && npm run dev    # http://localhost:3000
```

---

## The pattern used everywhere

Every live page does the same two-step dance:

1. **HTTP fetch on mount** — so the page has content immediately instead of an
   empty screen while a socket handshakes.
2. **WebSocket subscription** — replaces that data as updates arrive.

If you understand this pattern you understand the whole frontend. It shows up
in `GameDataProvider`, `PropsPageClient`, and `GameClient` identically.

---

## Routes

| URL | File | Purpose |
| --- | --- | --- |
| `/` | [`page.tsx`](../frontend/src/app/page.tsx) | Dashboard: games + standings |
| `/games/[id]` | [`games/[id]/page.tsx`](../frontend/src/app/games/) | One game in detail, win-probability graph |
| `/on/[id]` | [`on/[id]/page.tsx`](../frontend/src/app/on/) | Games for a specific date |
| `/props` | [`props/page.tsx`](../frontend/src/app/props/) | Player projections |
| `/info` | [`info/page.tsx`](../frontend/src/app/info/) | Static info page |

[`layout.tsx`](../frontend/src/app/layout.tsx) wraps everything in
`GameDataProvider` and `Navbar`, and holds the page `<title>`. It also inlines
a small script that applies the saved light/dark theme before first paint, so
there's no flash of the wrong theme.

---

## Backend URL resolution

[`backend.ts`](../frontend/src/app/backend.ts) is the single place the backend
address is decided. Everything else imports from it.

```ts
BACKEND_BASE_URL   // from NEXT_PUBLIC_BACKEND_URL, defaults to http://localhost:8000
BACKEND_WS_URL     // same host with http -> ws
backendApiUrl(p)   // BACKEND_BASE_URL + path
```

`normalizeBackendBase()` handles a bare host without a scheme: `localhost` and
`127.0.0.1` get `http://`, anything else gets `https://`. The WebSocket URL is
derived by string-replacing the protocol, so `https` correctly becomes `wss`.
You never configure the socket URL separately.

Override with `frontend/.env.local`:

```
NEXT_PUBLIC_BACKEND_URL=http://localhost:8000
```

`NEXT_PUBLIC_` is required — Next.js only exposes variables with that prefix to
browser code.

---

## GameDataProvider

[`GameDataProvider.tsx`](../frontend/src/app/GameDataProvider.tsx) — a React
context holding the shared game + standings state. Wraps the whole app, so any
component can call `useGameData()` instead of fetching for itself.

Provides:

```ts
games, gamesLoading, status, error, reconnect, standings, standingsLoading
```

What it does:

- Fetches `/api/games` once on mount.
- Opens the WebSocket. The backend auto-subscribes new connections to the
  `games` topic, so no subscribe message is needed for the dashboard.
- On each message, replaces the games array.
- **Refetches standings when a game goes final.** It diffs previous vs incoming
  status looking for a transition into `"final"` — that's the only time
  standings can change, so this avoids polling them.
- Auto-reconnects on close: 5s apart, up to 10 attempts, then gives up and
  exposes `status: "disconnected"`. `reconnect()` lets the UI offer a retry.

A `gamesRef` mirrors the games state. That's there so the `onmessage` closure
can read the current value without being recreated on every update.

---

## Per-page data

**Props page** — [`PropsPageClient.tsx`](../frontend/src/app/props/PropsPageClient.tsx)
fetches `/api/props`, then subscribes to the `props` topic. Optionally pulls
sportsbook lines from `/api/props/odds/{player}` for comparison.

**Game detail** — [`GameClient.tsx`](../frontend/src/app/games/[id]/GameClient.tsx)
fetches `/api/games/stats/{id}`, then sends:

```json
{"action": "subscribe", "topic": "game:401857099"}
```

This is what triggers the backend's `detailed_poll_loop` to start fetching
detail for that game. Nobody on the page → the backend doesn't do that work.
It's a real client-driven optimization, not just bookkeeping.

---

## Components and shared files

| File | Purpose |
| --- | --- |
| `components/Navbar.tsx` | Top bar, logo, nav links |
| `components/DateNav.tsx` | Date picker driving `/on/[id]` |
| `components/ThemeToggle.tsx` | Light/dark toggle (persisted in `localStorage`) |
| `games/GameCard.tsx` | Game tile on the dashboard |
| `standings/Standings.tsx` | Standings table |
| `props/PropCard.tsx` | One player's projection |
| `resources/colors.tsx` | Team primary/secondary colors by abbreviation |
| `types.ts` | Shared TypeScript types (`Game`, `StandingsResponse`, …) |
| `dateId.ts` | Date ↔ route-id helpers |

### Team assets

Logos and headshots are built from ESPN CDN URL patterns:

```
https://a1.espncdn.com/combiner/i?img=/i/teamlogos/wnba/500/{abbrev}.png&h=456&w=456
https://a.espncdn.com/i/headshots/wnba/players/full/{athlete_id}.png
```

Two gotchas worth knowing:

- The WNBA logo path has **no `/scoreboard/` segment**. The NBA URLs used
  `/500/scoreboard/{abbrev}.png`; that 404s for most WNBA teams.
- `colors.tsx` is keyed by abbreviation, and WNBA reuses many NBA
  abbreviations for different franchises (ATL, CHI, DAL, IND, MIN, NY, PHX,
  POR, TOR, WSH, LA, GS). Mixing an NBA palette in gives the Atlanta Dream the
  Hawks' colors. Keep the two maps separate.

Not every player has a headshot — some IDs 404. Keep a fallback image.

---

## Tests

```bash
cd frontend
npm test           # Jest unit tests
npm run test:e2e   # Playwright
```
