// Runs before the page is drawn, so that a chosen theme does not flash. Storage may be denied.
(() => {
  const names = ['system', 'light', 'dark'], root = document.documentElement;
  let now = 'system';
  try { now = localStorage.getItem('hf-theme') || now; } catch { /* the choice lasts until the page is closed */ }
  if (!names.includes(now)) now = 'system';
  const show = () => {
    if (now === 'system') root.removeAttribute('data-theme'); else root.dataset.theme = now;
    const button = document.getElementById('theme');
    if (button) button.textContent = `Theme: ${now}`;
  };
  show();
  document.addEventListener('DOMContentLoaded', show);
  document.addEventListener('click', event => {
    if (event.target.id !== 'theme') return;
    now = names[(names.indexOf(now) + 1) % names.length];
    try { localStorage.setItem('hf-theme', now); } catch { /* as above */ }
    show();
  });
})();
