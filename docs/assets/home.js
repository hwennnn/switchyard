const copy = document.querySelector("#copy")
const feedback = document.querySelector("#feedback")
const requirements = feedback.textContent
let reset
copy.hidden = false
copy.addEventListener("click", async () => {
  const command = document.querySelector("#command")
  try {
    await navigator.clipboard.writeText(command.textContent.trim())
    feedback.textContent = "Install command copied"
  } catch {
    command.scrollIntoView({ block: "center" })
    window.getSelection().selectAllChildren(command)
    feedback.textContent = "Command selected below. Press ⌘C or Ctrl+C to copy."
  }
  clearTimeout(reset)
  reset = setTimeout(() => { feedback.textContent = requirements }, 3500)
})
