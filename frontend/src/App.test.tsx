// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import '@testing-library/jest-dom/vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import App from './App'

class OfflineWebSocket {
  onopen: ((event: Event) => void) | null = null
  onmessage: ((event: MessageEvent) => void) | null = null
  onclose: ((event: CloseEvent) => void) | null = null
  onerror: ((event: Event) => void) | null = null
  constructor(_url: string) {}
  close() {}
}

describe('AIOps dashboard navigation and unavailable API state', () => {
  beforeEach(() => {
    vi.stubGlobal('WebSocket', OfflineWebSocket)
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('API unavailable')))
  })

  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('opens each of the six dashboard views and surfaces the API error', async () => {
    render(<App />)
    expect(await screen.findByText(/API data unavailable/)).toBeInTheDocument()

    for (const page of ['Overview', 'Containers', 'Incidents', 'AI Analysis', 'Recovery', 'Analytics']) {
      fireEvent.click(screen.getByRole('button', { name: page }))
      expect(screen.getByRole('heading', { level: 1, name: page })).toBeInTheDocument()
    }
  })
})
