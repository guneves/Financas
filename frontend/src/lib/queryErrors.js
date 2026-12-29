// O erro de leitura no aviso da tela (useReportQueryError, lib/queries.js). Puro,
// testado em queryErrors.test.js.

// Varias queries na mesma tela: o primeiro erro da lista.
export function firstQueryError(queries) {
  return [].concat(queries).find((query) => query.error)?.error
}

// Mostra o erro e devolve a limpeza: quando a leitura volta a dar certo, o aviso
// sai, se ainda for ele o que esta na tela.
export function reportError(error, report, fallback) {
  if (!error) return undefined
  const message = error.message || fallback
  report(message)
  return () => report((current) => (current === message ? '' : current))
}
