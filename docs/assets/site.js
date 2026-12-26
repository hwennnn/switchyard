const search = document.querySelector("#search")
const toggle = document.querySelector("#__search")
const query = document.querySelector(".md-search__input")
const drawer = document.querySelector("#drawer")

// Material consumes the q parameter when its initial search overlay closes.
// Keep bookmarked URLs intact without adding another Back entry.
const bookmark = new URL(location.href)
if (bookmark.searchParams.has("q") && document.querySelector(".legacy, .doc-grid, #quickstart")) {
  toggle.addEventListener("change", () => {
    if (!toggle.checked && location.pathname === bookmark.pathname && location.hash === bookmark.hash) {
      history.replaceState(history.state, "", bookmark)
    }
  }, { once: true })
}

// Material closes overlays 125 ms after navigation. Keep a newly requested
// search open if that delayed reset arrives while the reader is typing.
let openedAt
let resetGuard

// Back can arrive before Material releases its mobile scroll lock. Let the
// browser restore the destination instead of replaying the previous offset.
window.addEventListener("popstate", () => {
  if (document.body.hasAttribute("data-md-scrolllock")) {
    document.body.removeAttribute("data-md-scrolllock")
    document.body.style.top = ""
  }
})
search.addEventListener("click", () => {
  openedAt = location.href
  clearTimeout(resetGuard)
  resetGuard = setTimeout(() => { openedAt = null }, 250)
  drawer?.close()
  if (!toggle.checked) toggle.click()
  query.focus()
})
document.addEventListener("keydown", event => {
  if (event.key === "Escape" || event.key === "Tab" || event.key === "Enter") {
    openedAt = null
  }
  const shortcut = (event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k"
  const slash = event.key === "/" && !event.target.matches("input, textarea, [contenteditable]")
  if (shortcut || slash) {
    event.preventDefault()
    search.click()
  }
})
document.addEventListener("pointerdown", () => { openedAt = null })
toggle.addEventListener("click", event => {
  if (!toggle.checked && !event.isTrusted && openedAt === location.href) {
    event.preventDefault()
  }
})
toggle.addEventListener("change", () => {
  if (!toggle.checked) search.focus({ preventScroll: true })
})

if (drawer) {
  const panels = document.querySelectorAll(".guide-list, .outline")
  const menu = document.querySelector("#menu")
  const locationButton = document.querySelector(".location")
  menu.hidden = false
  if (locationButton) locationButton.hidden = false
  menu.addEventListener("click", () => {
    drawer.append(...panels)
    drawer.showModal()
    drawer.scrollTop = 0
  })
  locationButton?.addEventListener("click", () => {
    drawer.append(...[...panels].reverse())
    drawer.showModal()
    drawer.scrollTop = 0
  })
  drawer.addEventListener("close", () => drawer.before(...panels))
  drawer.addEventListener("click", event => {
    if (event.target.closest("a") || event.clientX > drawer.offsetWidth) drawer.close()
  })

  // Only scrollable tables need an extra keyboard stop.
  const tables = new ResizeObserver(entries => {
    for (const { target } of entries) {
      if (target.scrollWidth > target.clientWidth) target.tabIndex = 0
      else target.removeAttribute("tabindex")
    }
  })
  window.addEventListener("load", () => {
    document.querySelectorAll("article .md-typeset__scrollwrap").forEach(panel => tables.observe(panel))
  })

  if (locationButton) trackSection(locationButton, drawer)
}

function trackSection(locationButton, drawer) {
  const links = [...document.querySelectorAll(".outline a")]
  const headings = links.map(link => document.getElementById(decodeURIComponent(link.hash.slice(1))))
  let current
  function locateSection() {
    if (drawer.open || document.body.hasAttribute("data-md-scrolllock")) return
    const top = document.querySelector(".md-header").offsetHeight + 32
    const end = window.scrollY + innerHeight >= document.documentElement.scrollHeight - 1
    const index = end ? links.length - 1 : headings.findLastIndex(h => h && h.getBoundingClientRect().top <= top)
    const next = links[index]
    if (current === next) return
    current?.removeAttribute("aria-current")
    current = next
    locationButton.querySelector("span").textContent = current?.textContent || "On this page"
    if (!current) return
    current.setAttribute("aria-current", "location")
    const panel = current.parentElement
    if (!drawer.open && panel.scrollHeight > panel.clientHeight) {
      panel.scrollTop = current.offsetTop - panel.clientHeight / 2
    }
  }
  window.addEventListener("scroll", locateSection)
  window.addEventListener("resize", locateSection)
  window.addEventListener("hashchange", locateSection)
  locateSection()
}
