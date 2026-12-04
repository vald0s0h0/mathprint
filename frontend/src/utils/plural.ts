// Accord en nombre des libellés de l'interface.
//
// On écrit la phrase une seule fois, avec les marques du pluriel entre
// parenthèses : « exercice(s) publié(s) ». Seules (s), (x) et (es) sont
// reconnues. En français, 0 et 1 restent au singulier.
//
//   plural(1, 'copie(s) corrigée(s)')  -> 'copie corrigée'
//   count(3, 'copie(s) corrigée(s)')   -> '3 copies corrigées'

const MARK = /\((s|x|es)\)/g

export function plural(n: number | null | undefined, phrase: string): string {
  const many = Math.abs(n ?? 0) >= 2
  return phrase.replace(MARK, (_, suffix: string) => (many ? suffix : ''))
}

export function count(n: number | null | undefined, phrase: string): string {
  return `${n ?? 0} ${plural(n, phrase)}`
}
