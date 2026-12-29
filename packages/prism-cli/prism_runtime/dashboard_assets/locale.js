'use strict';
// Only static application UI and named slots are localized. Never walk the report DOM.
const ui = (() => {
  const messages = JSON.parse(document.querySelector('meta[name="prism-locales"]').content);
  const choice = document.getElementById('displayLang');
  const stored = sessionStorage.getItem('prism.displayLanguage');
  const lang = ['ja', 'en'].includes(stored) ? stored : document.documentElement.lang;
  document.documentElement.lang = choice.value = lang;
  const other = lang === 'ja' ? 'en' : 'ja';
  function format(key, ...args) {
    const value = messages[lang][key] ?? ('[' + other + '] ' + (messages[other][key] ?? key));
    return value.replace(/\{(\d+)\}/g, (_, n) => String(args[Number(n)-1]));
  }
  for (const item of document.querySelectorAll('[data-i18n]')) item.textContent = format(item.dataset.i18n);
  for (const prop of ['title','aria-label','placeholder']) {
    for (const item of document.querySelectorAll('[data-'+prop+']')) {
      item.setAttribute(prop, format(item.getAttribute('data-'+prop)));
    }
  }
  choice.addEventListener('change', () => {
    sessionStorage.setItem('prism.displayLanguage', choice.value);
    location.reload();
  });
  return format;
})();
