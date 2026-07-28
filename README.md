# sportsbetAI

## Description

sportsbetAI provides live win probability modeling and player performance projections for daily NBA matchups. The system ingests live NBA game data and runs predictive models to broadcast odds updates to all users in real time. Anyone from sports bettors to casual fans can perform pre-game analysis and monitor probabilities throughout each game, with a clear and interactive view of probabilities and statistics in one dashboard.

## Audience

Our ideal users are casual NBA fans and sports bettors who want a real-time view of matchup odds and player performance projections.

## Tech Stack

The frontend uses Next.js for its ease of use and compatibility with common backend services, routing, and Vercel deployment. The backend uses FastAPI for its built-in WebSocket support, which allows real-time retrieval of game state updates to drive live probabilities.

#### Frontend

- Next.js (React, TypeScript)
- Tailwind CSS

#### Backend

- FastAPI (Python)

#### Data & Modeling

- Pandas + NumPy
- scikit-learn

#### Database

- PostgreSQL

### User Roles

#### NBA Fans and Sports Bettors

The first user role is NBA fans who are actively watching games in real time and want another layer of information available to them during the game: live probabilities, player performance, and projections. These users focus on live NBA games and matchups, player projections for each game, and real-time win probabilities.

The second user role is sports bettors. They have a similar profile to the average NBA fan but lean more heavily on player projections and real-time win probabilities to make better-informed decisions. The platform serves both by ingesting live NBA game data and running predictive models that broadcast odds updates in real time, all in one dashboard.

# Installation

## Prerequisites

Before setting up the project, make sure you have the following installed:

- **Git** (for cloning the repository)
- **Python 3.11+** (recommended for FastAPI + scientific stack)
- **Node.js 20+** and **npm** (for Next.js 16 frontend)
- **pip** (comes with Python)
- _(Optional)_ Python’s built-in `venv` for virtual environments

You can verify installations with:

```bash
git --version
python3 --version
node --version
npm --version
```

## Dependencies

### Backend (Python / FastAPI)

- **FastAPI** – backend web framework
- **Uvicorn** – ASGI server for running FastAPI
- **Public ESPN API** – used to fetch NBA data (standings, games, etc.)
- **uvloop** – faster event loop (optional, used by Uvicorn)
- **pydantic** – data validation and serialization
- **PostgreSQL** - historical game data storage

### Frontend (Next.js)

- **Next.js** – React framework for frontend
- **React** – UI library
- **TypeScript** – type safety and better developer experience

All backend dependencies are listed in `backend/requirements.txt`.  
All frontend dependencies are listed in `frontend/package.json`.

## Installation Steps

### 1. Clone the repository

```bash
git clone <your-repo-url> sportsbetAI
cd sportsbetAI
```

### 2. Configure frontend backend URL

By default the frontend talks to a local backend at `http://localhost:8000`.
To point it somewhere else, create `frontend/.env.local`:

```bash
cd frontend
echo "NEXT_PUBLIC_BACKEND_URL=https://your-backend.onrender.com" > .env.local
```

Remove `frontend/.env.local` to fall back to localhost.

### 3. Backend setup

```bash
cd backend
python3 -m venv venv
source venv/bin/activate   # macOS / Linux
# venv\Scripts\Activate    # Windows

pip install -r requirements.txt
```

Create backend env file (`backend/.env`) with database credentials:

```bash
# preferred (Render-style single URL)
DATABASE_URL=postgresql://<user>:<password>@<host>:5432/<db_name>

# optional, only needed for player prop odds endpoint
ODDS_API_KEY=<your_odds_api_key>
```

If running with a local Postgres instead of `DATABASE_URL`, backend also supports:
`DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`.

Initialize database schema (first time only):

```bash
psql "<your_postgres_connection_url>" -f backend/sports-betting-db.sql
```

Run the backend server:

```bash
uvicorn main:app --reload
```

The backend will be available at:

```
http://localhost:8000
```

### 4. Frontend setup

In a new terminal:

```bash
cd frontend
npm install
npm run dev
```

The frontend will be available at:

```
http://localhost:3000
```

## Deployment

### Backend (Render Web Service)

Deploy from the `backend/` directory.

- **Build command**
  - `pip install -r requirements.txt`
- **Start command**
  - `uvicorn main:app --host 0.0.0.0 --port $PORT`
- **Required env vars**
  - `DATABASE_URL` (Postgres connection string)
  - `CORS_ORIGINS` (comma-separated list of allowed frontend origins)
- **Optional env vars**
  - `ODDS_API_KEY`
  - `CORS_ORIGIN_REGEX` (to allow preview/branch deployments)

Notes:
- WebSocket endpoint is `/ws` on the same backend base URL.
- Historical game pages and persisted win-probability timelines rely on the database.

### Frontend (Vercel)

Deploy from the `frontend/` directory.

- **Required env vars**
  - `NEXT_PUBLIC_BACKEND_URL=https://<your-render-service>.onrender.com`

No separate WebSocket env var is required; frontend derives `ws://` / `wss://` automatically from `NEXT_PUBLIC_BACKEND_URL`.

# Functionality

This application provides real-time and near–real-time NBA analytics, including:

- **League Standings**
  - View current Eastern and Western Conference standings
  - Teams are ordered by conference rank
- **Live Games**
  - View active NBA games and scores
  - Backend polls NBA live data and broadcasts updates
- **Win Probability**
  - Live win probability modeling for active games
  - Historical probability timeline persistence for completed games
- **Player Props**
  - Model-based player projections
  - Game-state status indicators (`Live`, `Pregame`, `Final`) with filters

Typical usage flow:

1. Start backend and frontend servers
2. Navigate to the frontend dashboard
3. View standings, live games, and evolving game data in one place

# Known Problems

- **Blocking NBA API calls**  
  Some NBA API calls are synchronous and may briefly block the event loop during fetches.

If something breaks, check:

- `backend/main.py`
- `backend/services/`
- Network requests to ESPN API

# Contributing

Fork it!

Create your feature branch:

```bash
git checkout -b my-new-feature
```

Commit your changes:

```bash
git commit -am "Add some feature"
```

Push to the branch:

```bash
git push origin my-new-feature
```

Submit a pull request 🎉

# License

This project is licensed under the **MIT License**. It builds on an
MIT-licensed upstream project; see [LICENSE.md](LICENSE.md) for the retained
copyright notices.
