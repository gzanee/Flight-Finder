// Runs in <head> before the styles paint: light is the default theme of the portal
// (Contrail Web recommendation); the theme menu can choose dark or the system setting.
try {
  const theme = localStorage.getItem('flight-finder-theme');
  if (theme === 'auto') document.documentElement.removeAttribute('data-theme');
  else document.documentElement.dataset.theme = theme === 'dark' ? 'dark' : 'light';
} catch { document.documentElement.dataset.theme = 'light'; }
