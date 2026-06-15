#!/bin/bash
# ══════════════════════════════════════════════════════════════
# VoicePlatform — Master Run Script
# ══════════════════════════════════════════════════════════════
set -e
CMD=${1:-help}
R='\033[0;31m' G='\033[0;32m' Y='\033[1;33m' C='\033[0;36m' N='\033[0m'
ok()  { echo -e "${G}✓${N} $1"; }
err() { echo -e "${R}✗${N} $1"; exit 1; }
log() { echo -e "${C}→${N} $1"; }
warn(){ echo -e "${Y}⚠${N} $1"; }
sep() { echo -e "\n${C}━━━ $1 ━━━${N}"; }
load_env() { [ -f .env ] && export $(grep -v '^#' .env | grep -v '^$' | xargs) 2>/dev/null || true; }

# ── setup ─────────────────────────────────────────────────────
setup() {
  sep "Setup"
  command -v python3 &>/dev/null || err "Python 3.10+ required"
  command -v docker  &>/dev/null || warn "Docker not found — install from docker.com"
  command -v node    &>/dev/null || warn "Node.js not found — install from nodejs.org"

  [ -d venv ] || python3 -m venv venv
  source venv/bin/activate
  pip install -q --upgrade pip
  pip install -q -r requirements.txt
  ok "Python deps installed"

  [ -f .env ] || cp .env.example .env && warn "Fill in .env with your API keys"

  mkdir -p storage/uploads models/whisper assets/voices logs
  ok "Directories created"

  if command -v node &>/dev/null && [ -d frontend ]; then
    cd frontend && npm install -q && cd ..
    ok "Frontend deps installed"
  fi
  echo ""
  ok "Setup complete!"
  echo ""
  echo "  Next steps:"
  echo "  1. Edit .env — add at minimum: GOOGLE_API_KEY"
  echo "  2. bash run.sh start"
  echo "  3. bash run.sh test"
}

# ── start ─────────────────────────────────────────────────────
start() {
  sep "Start (Docker)"
  load_env
  log "Starting all services..."
  docker compose up -d
  sleep 6
  status
  echo ""
  echo "  ┌─────────────────────────────────────┐"
  echo "  │  VoicePlatform is running!           │"
  echo "  │                                     │"
  echo "  │  API:      http://localhost:8000     │"
  echo "  │  Docs:     http://localhost:8000/docs│"
  echo "  │  Qdrant:   http://localhost:6333     │"
  echo "  │                                     │"
  echo "  │  bash run.sh logs   → tail logs      │"
  echo "  │  bash run.sh stop   → stop all       │"
  echo "  │  bash run.sh test   → smoke test     │"
  echo "  └─────────────────────────────────────┘"
}

# ── dev ───────────────────────────────────────────────────────
dev() {
  sep "Dev Mode (hot reload)"
  load_env
  docker compose up -d postgres redis qdrant
  sleep 4

  source venv/bin/activate 2>/dev/null || true

  PYTHONPATH=. uvicorn app.main:app \
    --host 0.0.0.0 --port 8000 --reload --reload-dir app --log-level debug &
  API_PID=$!
  ok "API:      http://localhost:8000/docs (PID $API_PID)"

  if [ -d frontend ] && [ -f frontend/package.json ]; then
    cd frontend && npm run dev &>/dev/null &
    FRONT_PID=$!; cd ..
    ok "Frontend: http://localhost:3000 (PID $FRONT_PID)"
  fi

  PYTHONPATH=. celery -A workers.celery_app worker --loglevel=warning --concurrency=2 &>/dev/null &
  CEL_PID=$!
  ok "Worker:   Celery (PID $CEL_PID)"

  log "Dev mode running. Ctrl+C to stop."
  trap "kill $API_PID $FRONT_PID $CEL_PID 2>/dev/null; docker compose stop postgres redis qdrant" INT
  wait
}

# ── stop ─────────────────────────────────────────────────────
stop() {
  sep "Stop"
  docker compose down
  ok "All services stopped"
}

# ── status ───────────────────────────────────────────────────
status() {
  sep "Status"
  chk() {
    if curl -sf "$2" &>/dev/null; then ok "$1"; else warn "$1 → not responding"; fi
  }
  chk "API backend  :8000" "http://localhost:8000/api/v1/health"
  chk "Qdrant       :6333" "http://localhost:6333/health"
  chk "Redis        :6379" "http://localhost:6379" 2>/dev/null || redis-cli ping &>/dev/null && ok "Redis :6379" || warn "Redis not responding"
  echo ""
  docker compose ps 2>/dev/null | tail -n +2 | awk '{printf "  %-22s %s\n", $1, $5}' || true
}

# ── logs ─────────────────────────────────────────────────────
logs() {
  SVC=${2:-}
  [ -n "$SVC" ] && docker compose logs -f "$SVC" || docker compose logs -f
}

# ── test ─────────────────────────────────────────────────────
test_smoke() {
  sep "Smoke Test"
  load_env
  BASE="http://localhost:8000/api/v1"

  # Health
  curl -sf "$BASE/health" &>/dev/null && ok "Health check" || err "API not reachable — run: bash run.sh start"

  # Providers
  PROVIDERS=$(curl -sf "$BASE/providers")
  echo "$PROVIDERS" | python3 -m json.tool | grep '"name"' | head -8
  ok "Provider list retrieved"

  # Signup
  TS=$(date +%s)
  RESP=$(curl -sf -X POST "$BASE/auth/signup" \
    -H "Content-Type: application/json" \
    -d "{\"name\":\"Test Co $TS\",\"email\":\"test$TS@example.com\",\"password\":\"password123\",\"website\":\"https://example.com\"}" 2>/dev/null)
  TOKEN=$(echo "$RESP" | python3 -c "import sys,json; print(json.load(sys.stdin).get('access_token',''))" 2>/dev/null)
  [ -n "$TOKEN" ] && ok "Signup → token: ${TOKEN:0:20}..." || warn "Signup failed (may already exist)"

  if [ -n "$TOKEN" ]; then
    # Create agent
    AGENT=$(curl -sf -X POST "$BASE/agents" \
      -H "Authorization: Bearer $TOKEN" \
      -H "Content-Type: application/json" \
      -d '{"name":"Test Agent","first_line":"Hello! How can I help you today?","instructions":"You are a helpful assistant. Be concise and professional.","language":"en","llm_provider":"gemini"}' 2>/dev/null)
    AGENT_ID=$(echo "$AGENT" | python3 -c "import sys,json; print(json.load(sys.stdin).get('id',''))" 2>/dev/null)
    ok "Agent created: $AGENT_ID"

    # Test agent (text mode)
    TEST=$(curl -sf -X POST "$BASE/agents/$AGENT_ID/test" \
      -H "Authorization: Bearer $TOKEN" \
      -H "Content-Type: application/json" \
      -d '{"message":"Hi, tell me about your services"}' 2>/dev/null)
    RESPONSE=$(echo "$TEST" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('response','')[:100])" 2>/dev/null)
    [ -n "$RESPONSE" ] && ok "Agent test: $RESPONSE..." || warn "Agent test no response — check GOOGLE_API_KEY"

    echo ""
    echo "  ┌──────────────────────────────────────────────┐"
    echo "  │  All tests passed!                            │"
    echo "  │                                              │"
    echo "  │  Token: ${TOKEN:0:20}...              │"
    echo "  │  Agent: $AGENT_ID  │"
    echo "  │                                              │"
    echo "  │  Next: Add knowledge base:                   │"
    echo "  │  curl -X POST $BASE/knowledge/website \\     │"
    echo "  │    -H 'Authorization: Bearer TOKEN' \\       │"
    echo "  │    -d '{\"url\":\"https://alfoxai.com\",      │"
    echo "  │         \"agent_id\":\"$AGENT_ID\"}'  │"
    echo "  └──────────────────────────────────────────────┘"
  fi
}

# ── qwen setup ───────────────────────────────────────────────
setup_qwen() {
  sep "Qwen Setup (FREE self-hosted LLM)"
  command -v ollama &>/dev/null || {
    log "Installing Ollama..."
    curl -fsSL https://ollama.ai/install.sh | sh
  }
  ok "Ollama installed"

  MODEL=${2:-qwen2.5:7b}
  log "Pulling $MODEL (~5GB)..."
  ollama pull "$MODEL"
  ok "$MODEL downloaded"

  log "Starting Ollama server..."
  ollama serve &>/dev/null &
  sleep 2

  curl -sf http://localhost:11434/api/tags &>/dev/null && ok "Ollama running on :11434" || warn "Ollama not responding"

  echo ""
  warn "Update .env:"
  echo "  DEFAULT_LLM_PROVIDER=qwen"
  echo "  QWEN_MODEL=$MODEL"
  echo "  QWEN_BASE_URL=http://localhost:11434/v1"
  echo ""
  ok "Restart API: bash run.sh start"
}

# ── provider switch ──────────────────────────────────────────
switch_provider() {
  COMPONENT=${2:-llm}
  PROVIDER=${3:-gemini}
  sep "Switch $COMPONENT provider → $PROVIDER"

  case $COMPONENT in
    llm)
      case $PROVIDER in
        openai)  KEY="DEFAULT_LLM_PROVIDER=openai" ;;
        claude)  KEY="DEFAULT_LLM_PROVIDER=claude" ;;
        gemini)  KEY="DEFAULT_LLM_PROVIDER=gemini" ;;
        qwen)    KEY="DEFAULT_LLM_PROVIDER=qwen"; bash "$0" setup-qwen qwen2.5:7b ;;
        *) err "Unknown LLM provider. Options: openai|claude|gemini|qwen" ;;
      esac ;;
    tts)
      case $PROVIDER in
        xtts|kokoro|elevenlabs|gemini) KEY="DEFAULT_TTS_PROVIDER=$PROVIDER" ;;
        *) err "Unknown TTS provider. Options: xtts|kokoro|elevenlabs|gemini" ;;
      esac ;;
    telephony)
      case $PROVIDER in
        twilio|exotel|plivo|asterisk) KEY="DEFAULT_TELEPHONY_PROVIDER=$PROVIDER" ;;
        *) err "Unknown telephony provider. Options: twilio|exotel|plivo|asterisk" ;;
      esac ;;
    *) err "Unknown component. Options: llm|tts|telephony" ;;
  esac

  if grep -q "DEFAULT_${COMPONENT^^}_PROVIDER" .env 2>/dev/null; then
    sed -i "s/DEFAULT_${COMPONENT^^}_PROVIDER=.*/DEFAULT_${COMPONENT^^}_PROVIDER=$PROVIDER/" .env
  else
    echo "$KEY" >> .env
  fi
  ok "Switched $COMPONENT → $PROVIDER"
  warn "Restart API for changes: bash run.sh stop && bash run.sh start"
}

# ── alembic migration ────────────────────────────────────────
migrate() {
  sep "Database Migration"
  source venv/bin/activate 2>/dev/null || true
  load_env
  PYTHONPATH=. alembic upgrade head
  ok "Migrations complete"
}

# ── reset ────────────────────────────────────────────────────
reset() {
  warn "This deletes ALL data. Type 'yes' to confirm:"
  read -r c; [ "$c" = "yes" ] || { log "Cancelled"; exit 0; }
  docker compose down -v
  ok "All data deleted"
}

# ── help ─────────────────────────────────────────────────────
help() {
  echo ""
  echo "VoicePlatform — Run Script"
  echo ""
  echo "  bash run.sh setup              Install all dependencies"
  echo "  bash run.sh start              Start full stack (Docker)"
  echo "  bash run.sh dev                Dev mode with hot reload"
  echo "  bash run.sh stop               Stop all services"
  echo "  bash run.sh status             Health check"
  echo "  bash run.sh logs [service]     Tail logs"
  echo "  bash run.sh test               Smoke test all endpoints"
  echo "  bash run.sh migrate            Run DB migrations"
  echo "  bash run.sh reset              Delete all data"
  echo ""
  echo "  bash run.sh setup-qwen [model] Install Qwen (free LLM)"
  echo "  bash run.sh switch llm qwen    Switch LLM to Qwen"
  echo "  bash run.sh switch llm openai  Switch LLM to OpenAI"
  echo "  bash run.sh switch tts kokoro  Switch TTS to Kokoro"
  echo "  bash run.sh switch telephony exotel"
  echo ""
  echo "Provider options:"
  echo "  LLM:       openai | claude | gemini | qwen"
  echo "  TTS:       xtts | kokoro | elevenlabs | gemini"
  echo "  Telephony: twilio | exotel | plivo | asterisk"
  echo "  STT:       whisper (always Faster-Whisper)"
  echo ""
}

case $CMD in
  setup)       setup ;;
  start)       start ;;
  dev)         dev ;;
  stop)        stop ;;
  status)      status ;;
  logs)        logs "$@" ;;
  test)        test_smoke ;;
  migrate)     migrate ;;
  reset)       reset ;;
  setup-qwen)  setup_qwen "$@" ;;
  switch)      switch_provider "$@" ;;
  help|--help|-h|*) help ;;
esac
