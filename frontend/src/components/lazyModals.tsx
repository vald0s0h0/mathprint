// Grandes modales et assistants chargés à la demande (audit du 04/12, décision 19) :
// hors du paquet principal, téléchargés à la première ouverture, puis gardés montés.
import { lazy, Suspense, type ComponentProps } from 'react'
import { useMountedOnce } from '../utils/useMountedOnce'

const RefineCorrectionModalImpl = lazy(() => import('./RefineCorrectionModal'))
const OcrAssistantImpl = lazy(() => import('./OcrAssistant'))
const AppreciationsModalImpl = lazy(() => import('./AppreciationsModal'))
const SubjectWizardImpl = lazy(() => import('../pages/subjects/SubjectWizard'))
const SujetWizardImpl = lazy(() => import('../pages/sujets/SujetWizard'))

export function RefineCorrectionModal(props: ComponentProps<typeof RefineCorrectionModalImpl>) {
  return useMountedOnce(props.opened)
    ? <Suspense fallback={null}><RefineCorrectionModalImpl {...props} /></Suspense> : null
}

export function OcrAssistant(props: ComponentProps<typeof OcrAssistantImpl>) {
  return useMountedOnce(!!props.batch)
    ? <Suspense fallback={null}><OcrAssistantImpl {...props} /></Suspense> : null
}

export function AppreciationsModal(props: ComponentProps<typeof AppreciationsModalImpl>) {
  return useMountedOnce(props.opened)
    ? <Suspense fallback={null}><AppreciationsModalImpl {...props} /></Suspense> : null
}

export function SubjectWizard(props: ComponentProps<typeof SubjectWizardImpl>) {
  return useMountedOnce(props.opened)
    ? <Suspense fallback={null}><SubjectWizardImpl {...props} /></Suspense> : null
}

export function SujetWizard(props: ComponentProps<typeof SujetWizardImpl>) {
  return useMountedOnce(props.opened)
    ? <Suspense fallback={null}><SujetWizardImpl {...props} /></Suspense> : null
}
