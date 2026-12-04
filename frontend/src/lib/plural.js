// Contadores no singular ou no plural, sem "conta(s)": "0 contas", "1 conta",
// "3 contas" (o mesmo countText do APK, ui/components/TextLogic.kt). Zero e
// plural, como se fala.
export function pluralWord(count, one, many) {
  return Number(count) === 1 ? one : many
}

export function countText(count, one, many) {
  const value = Number(count) || 0
  return `${value} ${pluralWord(value, one, many)}`
}
