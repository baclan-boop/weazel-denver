/**
 * Запускает Discord-бота (bot/bot.py) дочерним процессом того же веб-сервиса.
 * Если бот упал, сайт продолжает работать, а бот перезапускается через минуту.
 */
'use strict';
const { spawn } = require('child_process');
const path = require('path');

const ROOT = path.join(__dirname, '..');

function startBot() {
  if (!process.env.DISCORD_TOKEN) return console.log('[bot] DISCORD_TOKEN не задан — бот не запущен');
  let child;
  let stopping = false;
  const run = () => {
    child = spawn('python3', ['-u', path.join(ROOT, 'bot', 'bot.py')], {
      stdio: 'inherit',
      env: { ...process.env, PYTHONPATH: path.join(ROOT, 'pydeps'), BOT_NO_WEB: '1' },
    });
    child.on('error', (e) => console.error('[bot] не удалось запустить:', e.message));
    child.on('close', (code) => {
      if (stopping) return;
      console.error(`[bot] остановился (код ${code}), перезапуск через 60 секунд`);
      setTimeout(run, 60000);
    });
  };
  run();
  for (const signal of ['SIGTERM', 'SIGINT']) {
    process.once(signal, () => {
      stopping = true;
      child.kill(signal);
      process.exit(0);
    });
  }
}

module.exports = { startBot };
