function followBookmark() {
  const link = document.getElementById(location.hash.slice(1))
  if (!link?.classList.contains("legacy")) return
  const destination = new URL(link.href)
  destination.search = location.search
  location.replace(destination)
}

window.addEventListener("hashchange", followBookmark)
followBookmark()
