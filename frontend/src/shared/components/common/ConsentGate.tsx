import { createContext, useContext, type ReactNode } from 'react'
import { useAuth } from '@/shared/contexts/AuthContext'
import { useUserConsent } from '@/shared/hooks/useUserConsent'
import UserConsentModal from './UserConsentModal'

const ConsentedContext = createContext(false)

/** Whether the consent modal is out of the way. A native <dialog> paints above it, so
 *  anything that opens by itself has to wait for this. */
export const useConsented = () => useContext(ConsentedContext)

interface Props {
  children: ReactNode
}

export function ConsentGate({ children }: Props) {
  const { user } = useAuth()
  const { consented, showConsent, giveConsent } = useUserConsent(user)

  return (
    <ConsentedContext.Provider value={consented}>
      {children}
      <UserConsentModal
        key={showConsent ? 'open' : 'closed'}
        show={showConsent}
        onConfirm={giveConsent}
      />
    </ConsentedContext.Provider>
  )
}
