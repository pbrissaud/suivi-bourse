/**
 * **Where statements are handed over** (« Relevé », #811, #1773): the import
 * page's first screen, before any file is in hand.
 *
 * The picker is the target and the rectangle is around it: what carries the
 * accessible name is a real `<input type="file">` (hidden from the reader's tree and
 * the tab order, so « Choisir des fichiers » is announced once: the button is what
 * a pointer or a keyboard reaches, and it clicks the input), and
 * the drop handler is the same call reached another way, so a reader without a
 * pointer is never left outside. A drag that carries no file — a selected word,
 * a link — is left alone, so the browser keeps its own behaviour for it.
 *
 * Several files at a time: every file of a drop, every file the picker
 * returns. They are read together in one preview, which names the file each
 * line comes from.
 */
import { type DragEvent, type ReactNode, useRef, useState } from 'react'
import { Upload } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { useI18n } from '@/lib/i18n'
import { cn } from '@/lib/utils'

/** The two formats, stated to the picker and to the reader alike. */
const ACCEPTED = '.csv,.xlsx'

export function UploadZone({
  onFiles,
  disabled = false,
  prompt,
  className,
  children,
}: {
  onFiles: (files: File[]) => void
  disabled?: boolean
  /** The sentence in the rectangle; the import page's by default. */
  prompt?: ReactNode
  className?: string
  /** Said under the button, inside the rectangle (the first run's two links). */
  children?: ReactNode
}) {
  const { t } = useI18n()
  const input = useRef<HTMLInputElement>(null)
  const [over, setOver] = useState(false)
  const carriesFile = (event: DragEvent) => event.dataTransfer.types.includes('Files')

  return (
    <div
      onDragOver={(event) => {
        if (!carriesFile(event)) return
        event.preventDefault()
        setOver(true)
      }}
      // Moving onto a child of the target also leaves the target: only a real
      // exit puts the highlight down.
      onDragLeave={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setOver(false)
      }}
      onDrop={(event) => {
        if (!carriesFile(event)) return
        event.preventDefault()
        setOver(false)
        const files = Array.from(event.dataTransfer.files ?? [])
        if (files.length > 0 && !disabled) onFiles(files)
      }}
      className={cn(
        'flex flex-col items-center gap-4 rounded-lg border border-dashed px-6 py-16 text-center',
        over && 'border-foreground',
        className,
      )}
    >
      <Upload aria-hidden className="size-5 text-muted-foreground" />
      {prompt === undefined ? (
        <p className="max-w-prose text-muted-foreground">{t('import.drop')}</p>
      ) : (
        <p className="max-w-prose">{prompt}</p>
      )}
      <input
        ref={input}
        type="file"
        aria-label={t('import.choose')}
        aria-hidden
        tabIndex={-1}
        accept={ACCEPTED}
        multiple
        className="sr-only"
        disabled={disabled}
        onChange={(event) => {
          const files = Array.from(event.target.files ?? [])
          event.target.value = ''
          if (files.length > 0) onFiles(files)
        }}
      />
      <Button type="button" disabled={disabled} onClick={() => input.current?.click()}>
        {t('import.choose')}
      </Button>
      {children}
    </div>
  )
}
