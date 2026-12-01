// pm2 config for the President Watch API ONLY (app name: watch-be).
// Used by scripts/deploy.ps1 and the first-time LAUNCH:  pm2 startOrReload scripts/ecosystem.config.js --update-env
// Port: WATCH_BE_PORT in the app's .env (default 5013). Listens on 127.0.0.1 only; the website proxies /api to it.
// One gunicorn worker on purpose: the collectors run as threads inside it, more workers would collect twice.
const fs = require('fs');
const path = require('path');

const root = path.join(__dirname, '..');
let port = 5013;
try {
  const match = fs.readFileSync(path.join(root, '.env'), 'utf8').match(/^WATCH_BE_PORT=(\d+)\s*$/m);
  if (match) port = Number(match[1]);
} catch (e) { /* no .env yet: default port */ }

module.exports = {
  apps: [{
    name: 'watch-be',
    cwd: root,
    script: path.join(root, '.venv', 'bin', 'gunicorn'),
    interpreter: 'none',
    args: `-k gthread -w 1 --threads 8 --timeout 300 -b 127.0.0.1:${port} app:app`,
    // These win over the .env file (python-dotenv never overrides variables already set).
    env: {
      PYTHONUNBUFFERED: '1',
      PYTHONIOENCODING: 'utf-8',
      FLASK_DEBUG: 'false',
      START_WORKERS: 'true',
      SOCKETIO_ASYNC_MODE: 'threading',
    },
    max_restarts: 10,
    restart_delay: 5000,
  }],
};
