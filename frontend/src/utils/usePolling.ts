import { useEffect, useRef } from 'react'

/**
 * Rafraîchissement périodique sobre pour le NAS (règle du correctif du 03/12) :
 * - l'appel suivant part `ms` APRÈS la réponse précédente, jamais deux en vol ;
 * - rien tant que l'onglet est masqué (un onglet oublié ouvert sur un poste du
 *   collège interrogeait le NAS toute la journée) ;
 * - un appel immédiat au retour sur l'onglet.
 *
 * `load` peut changer à chaque rendu : la dernière version est toujours appelée,
 * sans relancer la boucle. `enabled = false` suspend tout.
 */
export function usePolling(load: () => unknown, ms: number, enabled = true) {
  const latest = useRef(load)
  latest.current = load

  useEffect(() => {
    if (!enabled) return
    let stopped = false
    let inFlight = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const run = async () => {
      if (stopped || inFlight) return
      inFlight = true
      try { await latest.current() } catch { /* le prochain tour réessaie */ }
      inFlight = false
    }
    const loop = () => {
      if (stopped) return
      const next = () => { if (!stopped) timer = setTimeout(loop, ms) }
      if (document.hidden) next()
      else void run().finally(next)
    }
    loop()
    const onVisible = () => { if (!document.hidden) void run() }
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      stopped = true
      if (timer) clearTimeout(timer)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [ms, enabled])
}
