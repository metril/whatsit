export interface User {
  id: number;
  name: string;
  email: string | null;
  is_admin: boolean;
}
export interface Me {
  state: "setup" | "signed_out" | "signed_in";
  user: User | null;
}
export interface OidcIn {
  issuer: string;
  client_id: string;
  client_secret?: string;
  admin_group: string;
}
export interface TestResult {
  ok: boolean;
  message: string;
  models?: string[];
}
export interface Secret {
  set: boolean;
}
export type Provider = "anthropic" | "openai" | "gemini" | "ollama" | "openai_compat";
export interface Settings {
  public_url: string | null;
  oidc: {
    issuer: string | null;
    client_id: string | null;
    client_secret: Secret;
    admin_group: string | null;
    active: boolean;
  };
  homebox_url: string | null;
  paperless_url: string | null;
  labelmaker_url: string | null;
  labelmaker_key: Secret;
  /** The tape the labels are made for. */
  label_tape: Tape;
  /** Days after saving that a session's photo files are deleted. */
  photo_keep_days: number;
  /** Why photos are not on their own mount, or null. */
  photos_note: string | null;
  ai: {
    provider: Provider | null;
    model: string | null;
    monthly_limit_usd: number | null;
    ai_send_tags: boolean;
    /** What a new shoot starts with. */
    ai_mode: AiMode;
    barcode_lookup: boolean;
    anthropic_key: Secret;
    openai_key: Secret;
    gemini_key: Secret;
    ollama_url: string | null;
    compat_url: string | null;
    compat_key: Secret;
  };
  field_rules: FieldRules;
}
export type BuiltIn = "name" | "description" | "manufacturer" | "model_number" | "serial_number" | "size" | "quantity" | "notes" | "tags";
export interface CustomRule {
  name: string;
  rule: string;
}
export interface FieldRules {
  fields: Partial<Record<BuiltIn, string>>;
  custom: CustomRule[];
}
/** A Homebox field the AI may fill: its name and kind, nothing else. */
export interface CustomField {
  name: string;
  type: "text";
}
export type PromptName = "recognise" | "correct" | "label" | "match" | "find_look" | "find_rank" | "tidy" | "chat";
export type TryKind = "photo" | "photo_words" | "photo_collection" | "document" | "item" | "question";
export interface PromptView {
  name: PromptName;
  title: string;
  text: string;
  default_text: string;
  fixed: string;
  edited: boolean;
  version: number;
  default_improved: boolean;
  try_input: TryKind;
}
export interface PromptVersion {
  id: number;
  text: string;
  note: "edited" | "restored" | "reset" | "kept";
  saved_by: string | null;
  saved_at: string;
}
export interface TryIn {
  text: string;
  /** The photo as base64, no prefix. */
  photo?: string;
  words?: string;
  collection_id?: string;
  document_id?: string;
  item_id?: string;
  question?: string;
}
export interface TryRows {
  rows: { label: string; value: string }[];
  error: string | null;
}
export interface TryOut {
  current: TryRows;
  draft: TryRows;
}
/** Flat partial map; null clears. */
export type SettingsIn = Partial<{
  public_url: string | null;
  homebox_url: string | null;
  paperless_url: string | null;
  labelmaker_url: string | null;
  labelmaker_key: string | null;
  label_tape: Tape | null;
  photo_keep_days: number | null;
  ai_provider: Provider | null;
  ai_model: string | null;
  monthly_limit_usd: number | null;
  ai_send_tags: boolean | null;
  ai_mode: AiMode | null;
  barcode_lookup: boolean | null;
  anthropic_key: string | null;
  openai_key: string | null;
  gemini_key: string | null;
  ollama_url: string | null;
  compat_url: string | null;
  compat_key: string | null;
  field_rules: FieldRules;
}>;
export interface Conn {
  server_configured: boolean;
  connected: boolean;
  account: string | null;
  /** Homebox turned the key down (for example it expired): paste a new one. */
  needs_reconnect: boolean;
}
export interface Connections {
  homebox: Conn;
  paperless: Conn;
}
export type ConnService = keyof Connections;
export type TestService = "anthropic" | "openai" | "gemini" | "ollama" | "openai_compat" | "labelmaker";
export interface Health {
  status: "ok";
  version: string;
}
export interface Collection {
  id: string;
  name: string;
}
export interface CollectionList {
  collections: Collection[];
  /** Homebox couldn't be asked, so an earlier answer (under 12 hours old) is shown. */
  stale: boolean;
}
export interface Place {
  id: string;
  name: string;
  children: Place[];
}
export interface PlaceIn {
  name: string;
  parent_id: string | null;
}
export interface Receipt {
  id: string;
  sha256: string;
  bytes: number;
}
export interface Photo {
  id: string;
  group_id: string;
  /** stored: kept, the picture is still being made. ready: can be shown. unreadable: kept, but can't be opened. */
  state: "stored" | "ready" | "unreadable";
  width: number | null;
  height: number | null;
  taken_at: string;
  taken_by: string;
  /** The files were deleted some days after saving; Homebox has its own copy. */
  purged?: boolean;
}
export interface Group {
  id: string;
  place_id: string | null;
  place_path: string[];
  photos: Photo[];
}
export interface Session {
  id: string;
  collection: Collection;
  created_by: string;
  created_at: string;
  finished: boolean;
  groups: Group[];
  /** Who switched auto-save on, and when; null while it is off. */
  auto_save: { by: string; at: string } | null;
  /** Batch: photos are held until Finish or Read now. */
  ai_mode: AiMode;
}
export interface SessionSummary {
  id: string;
  created_by: string;
  created_at: string;
  finished: boolean;
  photo_count: number;
  cover_photo_id: string | null;
  /** Drafts waiting to be approved, and approved (or failed) ones waiting to be saved. */
  to_review: number;
  to_save: number;
  /** Ready, ticked labels not printed yet. */
  to_print: number;
}
export interface GroupIn {
  place_id: string | null;
  place_path: string[];
}
/** Dollars per million tokens. */
export interface Price {
  provider: Provider;
  model: string;
  input_usd: number;
  output_usd: number;
  edited: boolean;
}
export interface PriceList {
  checked: string;
  prices: Price[];
}
/** Both prices null puts the default back. */
export interface PriceIn {
  provider: Exclude<Provider, "ollama">;
  model: string;
  input_usd: number | null;
  output_usd: number | null;
}
export interface Usage {
  month: string;
  limit_usd: number | null;
  spent_usd: number;
  reserved_usd: number;
  unpriced_calls: number;
  people: { name: string; calls: number; usd: number }[];
}
export type PauseReason = "ai_off" | "limit" | "no_price" | "bad_key" | "no_credit" | "unsupported" | "unreachable" | "busy";
/** `on` says a service is set up, not that it works: `paused` says why reading is held. */
export interface AiStatus {
  on: boolean;
  provider: string | null;
  /** Every thing that leaves the app with a photo, in words. */
  sends: string[];
  paused: { reason: PauseReason; message: string } | null;
}
export type AiMode = "continuous" | "batch";
export type GroupState = "waiting" | "reading" | "held" | "paused" | "done" | "failed" | "unread";
export interface GroupAi {
  state: GroupState;
  message: string | null;
  /** The drafts are from before the newest photo change. */
  stale: boolean;
  photos_read: number;
}
export type Check = "size_needed" | "size_unconfirmed" | "assortment" | "ai_unsure" | "duplicate" | "new_tag" | "unchecked";
export type DraftState = "ready" | "approved" | "saving" | "saved" | "skipped" | "save_failed";
export type Box = [number, number, number, number];
export interface Tag {
  id: string;
  name: string;
}
/** What a draft may already be: an item in Homebox, or another draft on this sheet. */
export interface Duplicate {
  kind: "homebox" | "draft";
  id: string;
  name: string;
  why: "serial" | "model" | "name";
  url: string | null;
}
export interface Draft {
  id: string;
  group_id: string;
  by: "ai" | "person";
  name: string;
  description: string;
  manufacturer: string;
  model_number: string;
  serial_number: string;
  size: string;
  quantity: number;
  tags: Tag[];
  /** Tags to be made in Homebox when this is saved. */
  new_tags: string[];
  notes: string;
  /** Custom Homebox fields: name to value. Added when approved, never overwriting. */
  custom: Record<string, string>;
  /** Names the last edit left out because Settings no longer has them. */
  dropped_custom: string[];
  photo_id: string | null;
  /** left, top, width, height, each 0 to 1 of the whole photo */
  box: [number, number, number, number] | null;
  checks: Check[];
  state: DraftState;
  /** Sent back with every change, so two people can't overwrite each other. */
  revision: number;
  approved_by: string | null;
  /** Why it didn't save, in words. */
  problem: string | null;
  /** What will be cut out of the photo; null is the whole photo. */
  crop: Box | null;
  /** Where the saved item is in Homebox. */
  homebox_url: string | null;
  /** What happened to the item that is worth saying after it saved. */
  note: string | null;
  duplicates: Duplicate[];
  /** Safe to approve in bulk: the server's word, not worked out here. */
  sure: boolean;
  /** The item in Homebox that photos are added to; null makes a new item. */
  target_id: string | null;
  /** That item's name, as Homebox gave it when it was chosen. */
  target_name: string | null;
  add_quantity: boolean;
  /** The AI is rereading this item with the person's words; the old answer shows until it is done. */
  correcting: boolean;
  /** Saved by whatsit and nobody has changed the item since: it can still be taken back. */
  can_undo: boolean;
  /** Saved by auto-save, not by a person's approval. */
  auto: boolean;
  /** The barcode and QR texts read from this item's photos, without repeats. */
  codes: string[];
}
export interface ItemHit {
  id: string;
  name: string;
  place: string;
  url: string | null;
}
export interface TargetIn {
  revision: number;
  item_id: string | null;
  add_quantity: boolean;
}
export interface SureOut {
  approved: number;
  left: number;
}
/** Only what is sent changes. `crop: null` goes back to the automatic crop. */
export interface DraftEdit {
  revision: number;
  custom?: Record<string, string>;
  name?: string;
  description?: string;
  manufacturer?: string;
  model_number?: string;
  serial_number?: string;
  size?: string;
  notes?: string;
  quantity?: number;
  tags?: string[];
  photo_id?: string;
  crop?: Box | null;
  size_action?: "confirm" | "no_size";
  /** The whole list of new tags, not one more. */
  new_tags?: string[];
  dup_action?: "different";
}
export interface DraftsOut {
  groups: Record<string, GroupAi>;
  drafts: Draft[];
}
/** Merge: the first is kept, the others fold into it. Each is sent with the revision seen. */
export interface MergeIn {
  keep: { id: string; revision: number };
  others: { id: string; revision: number }[];
}

/** What changed in Homebox after whatsit saved an item. */
export interface UndoChange {
  field: string;
  saved: unknown;
  now: unknown;
}
/** What a scanned label named: a place, an item, or neither. */
export interface Scan {
  codes: string[];
  place: Place | null;
  item: ItemHit | null;
}

export interface FoundItem {
  id: string;
  name: string;
  /** Top down; empty when Homebox can't say where it is. */
  place: string[];
  reason: string;
  likely: boolean;
  url: string | null;
}
export interface Found {
  state: "found" | "not_found" | "nothing";
  looked_for: string;
  results: FoundItem[];
}

export type TapeFamily = "tze" | "hse_2_1" | "hse_3_1";
export interface Tape {
  width_mm: number;
  family: TapeFamily;
}
export type LabelState = "waiting" | "designing" | "ready" | "failed";
export type LabelKind = "id_tag" | "name_qr" | "text";
export interface Label {
  id: string;
  draft_id: string;
  name: string;
  photo_id: string | null;
  /** The photo's files were deleted some days after saving. */
  photo_purged: boolean;
  crop: [number, number, number, number] | null;
  state: LabelState;
  /** Made for another tape. */
  stale: boolean;
  kind: LabelKind | null;
  lines: string[];
  show_qr: boolean;
  warnings: string[];
  problem: string | null;
  picked: boolean;
  revision: number;
  printed: { by: string; at: string } | null;
}
export interface Print {
  id: string;
  by: string;
  state: "sending" | "printing" | "done" | "failed";
  label_ids: string[];
  printed_ids: string[];
  problem: string | null;
  created_at: string;
}
export interface LabelsOut {
  labels: Label[];
  tape: Tape;
  prints: Print[];
  /** The label maker is set up. */
  ready: boolean;
}

/** Documents from Paperless. */
export interface Named {
  id: number;
  name: string;
}
export interface DocChoices {
  connected: boolean;
  collection_id: string | null;
  tag_ids: number[];
  type_ids: number[];
  tags: Named[];
  types: Named[];
  checked_at: string | null;
  problem: string | null;
  /** Paperless could not be asked just now; the saved choices are still shown. */
  unreachable: boolean;
}
export interface DocChoicesIn {
  collection_id: string;
  tag_ids: number[];
  type_ids: number[];
}
export type DocField = "purchase_date" | "purchase_from" | "purchase_price" | "warranty_expires" | "warranty_details";
export interface DocProposal {
  field: DocField;
  value: string;
  /** What the item has now; null when empty or not read. */
  current: string | null;
  replace: boolean;
}
export interface DocLine {
  id: string;
  text: string;
  quantity: number | null;
  unit_price: number | null;
  item: { id: string; name: string } | null;
  reason: string;
  proposals: DocProposal[];
  /** The item is also on an earlier line. */
  shared: boolean;
  state: "waiting" | "saved" | "failed";
  problem: string | null;
}
export type DocState = "queued" | "matching" | "ready" | "failed" | "saving" | "saved" | "dismissed";
export interface DocSummary {
  id: string;
  doc_id: number;
  title: string;
  created: string | null;
  sender: string | null;
  link: string;
  state: DocState;
  revision: number;
  problem: string | null;
  saved_at: string | null;
  matched: number;
  total: number;
}
export interface DocReceipt extends Omit<DocSummary, "matched" | "total"> {
  lines: DocLine[];
}
export interface DocList {
  receipts: DocSummary[];
  checking: boolean;
  problem: string | null;
}

export type TidyField = "name" | "description" | "manufacturer" | "model_number" | "notes" | "tags" | "place";
export type TidyState = "queued" | "suggesting" | "ready" | "none" | "failed" | "saving" | "saved" | "undone" | "dismissed" | "gone";
export interface TidyPreviewIn {
  place_id: string | null;
  inside: boolean;
  q: string | null;
}
export interface Candidate {
  id: string;
  name: string;
  place: string[];
  score: number;
  reasons: string[];
}
export interface TidyPreview {
  items: Candidate[];
  total: number;
  capped?: boolean;
}
export interface TidyIn {
  item_ids: string[];
  photos: boolean;
  places: boolean;
}
export interface TidySuggestion {
  field: TidyField;
  now: string | null;
  value: string;
  reason: string;
  sure: boolean;
  fills: boolean;
  changed: boolean;
}
export interface TagPick {
  id: string | null;
  name: string;
  new: boolean;
  sure: boolean;
}
export interface TidyPlace {
  id: string;
  path: string[];
  now: string[];
  reason: string;
  changed: boolean;
}
export interface TidyItem {
  id: string;
  item_id: string;
  name: string;
  url: string | null;
  revision: number;
  state: TidyState;
  suggestions: TidySuggestion[];
  tags: TagPick[];
  place: TidyPlace | null;
  applied: TidyField[];
  problem: string | null;
  saved_at: string | null;
  /** The save's reply was lost, but Homebox already holds the change. */
  reached: boolean;
  /** A newer save of this item replaced this unconfirmed one. */
  superseded: boolean;
  /** Saved by reading Homebox back after a lost reply. */
  recovered: boolean;
}
export interface Tidy {
  id: string;
  collection_id: string;
  photos: boolean;
  places: boolean;
  created_at: string;
  items: TidyItem[];
  origin?: "tidy" | "chat";
  chat_id?: string | null;
}
export interface TidyApproveIn {
  revision: number;
  request_id: string;
  fields: Exclude<TidyField, "tags" | "place">[];
  tags: string[];
  place: boolean;
}

export interface Cited {
  id: string;
  name: string;
  place: string[];
  url: string | null;
}
export interface ChatPart {
  text?: string | null;
  item?: string | null;
}
export interface Proposal {
  tidy_id: string;
  items: TidyItem[];
  skipped: string[];
}
export interface ChatMessage {
  id: string;
  role: "person" | "whatsit";
  text: string;
  parts: ChatPart[];
  cited: Cited[];
  proposal: Proposal | null;
  created_at: string;
}
export interface Chat {
  id: string;
  collection_id: string;
  created_at: string;
  messages: ChatMessage[];
}
export interface ChatSummary {
  id: string;
  collection_id: string;
  created_at: string;
  title: string;
  count: number;
  touched_at: string;
}
export interface MessageIn {
  text: string;
  request_id: string;
}
