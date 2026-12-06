import type { ImportedEvent } from './time-api'

export interface CalendarImportProposal {
  id: string; kind: 'calendar_import'; state: string; base_revision: number; expires_at: string;
  missing_fields: string[];
  options: { option_id: string; payload_digest: string; impact: {
    source: { source_id: string; name: string; existing: boolean };
    from_date: string; until_date: string; mode: 'merge' | 'replace'; complete_coverage: boolean;
    recognized: number; counts: Record<'added' | 'changed' | 'cancelled' | 'kept', number>;
    outside_kept: number; cache_changed: boolean;
    rows: { change: 'added' | 'changed' | 'cancelled' | 'kept'; before: ImportedEvent | null; after: ImportedEvent | null }[]
  } }[]
}
