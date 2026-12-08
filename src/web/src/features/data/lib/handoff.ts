/**
 * The statements chosen on the empty ledger, carried to the import page.
 *
 * A `File` does not travel in a URL, and the page it goes to reads them once: a
 * module slot, emptied by the first reader, is the whole mechanism. One file is
 * a batch of one.
 */
let held: readonly File[] = []

export function handOver(files: readonly File[]): void {
  held = files
}

export function takeHandover(): readonly File[] {
  const files = held
  held = []
  return files
}
