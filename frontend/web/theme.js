// Set the scheme before first paint, even if the ledger request fails.
(() => {
  const key = 'bank-sinatra.theme'
  const root = document.documentElement
  const apply = mode => {
    root.dataset.theme = ['light', 'dark'].includes(mode) ? mode : 'auto'
  }
  try { apply(localStorage.getItem(key)) } catch { apply('auto') }
  document.addEventListener('DOMContentLoaded', () => {
    const select = document.getElementById('theme')
    select.value = root.dataset.theme
    select.onchange = () => {
      apply(select.value)
      try { localStorage.setItem(key, select.value) } catch {}
    }
    window.addEventListener('storage', event => {
      if (event.key !== key && event.key !== null) return
      apply(event.newValue)
      select.value = root.dataset.theme
    })
  })
})()
