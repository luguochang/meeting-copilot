import { type KeyboardEvent, type ReactNode } from 'react'

type TabsProps = {
  name: string
  label: string
  className: string
  items: { id: string; label: string; icon?: ReactNode }[]
  active: number
  onSelect: (index: number) => void
}

export function PreviewTabs({ name, label, className, items, active, onSelect }: TabsProps) {
  function navigate(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    const count = items.length
    const keys: Record<string, number> = {
      ArrowLeft: (index + count - 1) % count,
      ArrowRight: (index + 1) % count,
      Home: 0,
      End: count - 1,
    }
    const next = keys[event.key]
    if (typeof next !== 'number') return
    event.preventDefault()
    onSelect(next)
    document.getElementById(`${name}-tab-${items[next].id}`)?.focus({ preventScroll: true })
  }

  return (
    <div className={className} role="tablist" aria-label={label}>
      {items.map((item, index) => (
        <button
          key={item.id}
          id={`${name}-tab-${item.id}`}
          type="button"
          role="tab"
          tabIndex={active === index ? 0 : -1}
          aria-selected={active === index}
          aria-controls={`${name}-panel`}
          className={active === index ? 'is-active' : ''}
          onClick={() => onSelect(index)}
          onKeyDown={(event) => navigate(event, index)}
        >
          {item.icon}
          <span>{item.label}</span>
        </button>
      ))}
    </div>
  )
}
