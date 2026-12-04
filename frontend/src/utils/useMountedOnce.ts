import { useState } from 'react'

/** Vrai dès que `flag` l'a été une fois. Sert à monter un composant chargé à la
 *  demande à sa première ouverture, puis à le garder monté : il conserve son état
 *  d'une ouverture à l'autre, comme lorsqu'il était importé d'emblée. */
export function useMountedOnce(flag: boolean): boolean {
  const [seen, setSeen] = useState(flag)
  if (flag && !seen) setSeen(true)
  return seen || flag
}
