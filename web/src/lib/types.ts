export type Family = 'illustrious' | 'anima' | 'krea2'

export type ModelKind = 'checkpoint' | 'lora' | 'vae' | 'text_encoder' | 'upscaler' | 'detector' | 'embedding'

export interface LoraRef {
  id: string
  weight: number
}

export interface SecondPass {
  enabled: boolean
  upscaler: string
  scale: number
  steps: number
  denoise: number
  cfg: number | null
  sampler: string | null
  scheduler: string | null
  model: string | null
  // refine on another family (e.g. an anima base refined by krea2), missing = same family
  family?: Family | null
  // the refiner's own prompt / negative / loras when the family differs, missing = main prompt, empty, none
  prompt?: string | null
  negative?: string | null
  loras?: LoraRef[] | null
}

export interface DetailerPass {
  enabled: boolean
  detector: string
  prompt: string
  negative: string
  confidence: number
  dilate: number
  blur: number
  denoise: number
  steps: number
  padding: number
  // prompt is appended to the main prompt instead of replacing it
  appendPrompt?: boolean
}

export interface TiledRefine {
  enabled: boolean
  denoise: number
  steps: number
  tileSize: number
  padding: number
}

export interface FinalUpscale {
  enabled: boolean
  upscaler: string
  scale: number
  // img2img refine of the upscaled image tile by tile
  tiled?: TiledRefine | null
}

export interface GenRuntime {
  device: string
  nvidiaOptimizations?: boolean
  mlx?: boolean
}

export interface Variation {
  enabled: boolean
  // -1 = random per job
  seed: number
  strength: number
}

export interface InitImage {
  imageId: string
  denoise: number
  maskId: string | null
  maskBlur: number
  padding: number
  onlyMasked: boolean
  fill: 'original' | 'noise' | 'blur'
}

export interface GenParams {
  family: Family
  model: string
  vae: string | null
  textEncoder: string | null
  prompt: string
  negative: string
  width: number
  height: number
  steps: number
  cfg: number
  sampler: string
  scheduler: string
  seed: number
  clipSkip: number
  batchSize: number
  loras: LoraRef[]
  pag: { enabled: boolean; scale: number }
  cfgRescale: number
  // reuse deep model work between similar steps: 0 off, 1 light, 2 fast
  stepCache?: number
  // run only the cond half on some late steps, reusing the last guidance direction: 0 off, 1 light, 2 fast
  cfgCache?: number
  // guidance only where it matters (illustrious sigma (0.28, 5.42], anima reuses the direction below sigma 0.5)
  guidanceInterval?: boolean
  // normalized attention guidance with the negative prompt (anima), works at cfg 1
  nag?: { enabled: boolean; scale: number }
  // freeu v2 (illustrious)
  freeu?: boolean
  // adaptive projected guidance instead of plain cfg
  apg?: boolean
  // detail daemon: the model is told a slightly lower noise level mid run
  detail?: { enabled: boolean; amount: number }
  // anima-2.9b: skip its added blocks on the layout steps
  layerSkip?: boolean
  // anima: supersampled decode through the 2x upscale decoder
  vae2x?: boolean
  secondPass: SecondPass
  detailers: DetailerPass[]
  upscale: FinalUpscale
  init: InitImage | null
  // gallery stack root the result is filed under (inpaint results), stripped from saved params
  stackId?: string | null
  // the editor segments behind prompt/negative, so reusing an image restores its boilerplate
  segments?: { positive: PromptSegment[]; negative: PromptSegment[] } | null
  // variation seed: the base noise is blended toward noise from variation.seed
  variation?: Variation | null
  // set by the server on saved images: global settings that changed the pixels, ignored on reuse
  runtime?: GenRuntime | null
  // illustrious random source: missing = somnia (comfy compatible), 'gpu' / 'cpu' draw like a1111 / forge
  rng?: 'gpu' | 'cpu' | null
  // a1111 eta noise seed delta, offsets the ancestral noise seed in rng modes
  ensd?: number
}

export type JobStatus = 'queued' | 'running' | 'done' | 'error' | 'cancelled'

export interface Job {
  id: string
  params: GenParams
  status: JobStatus
  createdAt: number
  startedAt: number | null
  finishedAt: number | null
  images: GalleryItem[]
  error: string | null
  // queues a copy of itself when it finishes, until cancelled
  repeat?: boolean
  // set on jobs queued by an x/y/z grid
  grid?: { id: string; x: number; y: number; z: number } | null
}

export interface GridAxisValue {
  label: string
  // deep merged into the base params; "$sr": [search, replace] edits the prompts, "$lora": { id, weight } sets one lora
  patch: Record<string, unknown>
}

export interface GridAxis {
  kind: string
  label: string
  values: GridAxisValue[]
}

export type GridStatus = 'running' | 'composing' | 'done' | 'failed'

export interface GridCell {
  x: number
  y: number
  z: number
  jobId: string | null
  // stays queued while the job runs; compare jobId with the running job
  status: 'queued' | 'done' | 'error' | 'cancelled'
  item: GalleryItem | null
  error: string | null
}

export interface Grid {
  id: string
  createdAt: number
  finishedAt: number | null
  status: GridStatus
  base: GenParams
  // x, then optional y and z
  axes: GridAxis[]
  // z-major, then rows (y), then columns (x)
  cells: GridCell[]
  // composed image per z value (stack roots), filled once every cell finished
  images: GalleryItem[]
}

export type Phase = 'load' | 'encode' | 'sample' | 'second' | 'detail' | 'upscale' | 'refine' | 'decode' | 'save'

export interface Progress {
  jobId: string
  phase: Phase
  step: number
  total: number
  overall: number
  etaSec: number | null
  // smoothed seconds per denoising step, null outside sampling phases
  stepSec?: number | null
  preview: string | null
  label?: string | null
  // area being rendered (detailer, tiled refine), fractions of the whole image
  region?: Region | null
}

export interface Region {
  x: number
  y: number
  w: number
  h: number
}

export interface GalleryItem {
  id: string
  url: string
  thumbUrl: string
  width: number
  height: number
  seed: number
  createdAt: number
  // generation wall time in ms (whole job), missing on imported and older images
  genMs?: number | null
  params: GenParams | null
  stackId?: string | null
  // saved back from an external editor; sourceId is the image it was opened from
  editedWith?: { id: string; name: string } | null
  sourceId?: string | null
  updatedAt?: number
  // only on /api/gallery roots
  stackCount?: number
  stackCover?: string | null
  stackCoverId?: string | null
  stackCoverAlpha?: boolean
  // the whole cover item, shown for the stack in tiles and the lightbox
  stackCoverItem?: GalleryItem | null
  // chosen stack cover, only on roots
  coverId?: string | null
  // composed x/y/z grid image
  grid?: { id: string; z: number } | null
  favorite?: boolean
  albums?: string[]
  // has transparency (background removed)
  alpha?: boolean
}

export interface GalleryAlbum {
  name: string
  count: number
  cover: string | null
}

export interface LocalModel {
  id: string
  kind: ModelKind
  family: Family | null
  name: string
  path: string
  size: number
  mtime: number
  previewUrl: string | null
  civitai: CivitaiLocalInfo | null
}

export interface CivitaiLocalInfo {
  modelId: number
  versionId: number
  name: string
  versionName: string
  baseModel: string
  trainedWords: string[]
  nsfw: boolean
  // newer civitai version with the same base model, not installed (background update check)
  updateVersionId?: number | null
  updateVersionName?: string | null
}

// per-model defaults stored on the server; checkpoints keep sampling params, loras a weight
export type ModelDefaultParams = Partial<
  Pick<GenParams, 'steps' | 'cfg' | 'sampler' | 'scheduler' | 'clipSkip' | 'cfgRescale' | 'pag' | 'vae' | 'width' | 'height'>
>

export interface ModelDefaults {
  params?: ModelDefaultParams
  weight?: number
  updatedAt: number
}

export interface IdentifyState {
  running: boolean
  done: number
  total: number
}

export interface CivitaiFile {
  id: number
  name: string
  sizeKB: number
  type: string
  primary: boolean
  format: string | null
  fp: string | null
}

export interface CivitaiImage {
  id: number
  url: string
  width: number
  height: number
  nsfwLevel: number
  type: 'image' | 'video'
  meta: {
    prompt?: string
    negativePrompt?: string
    sampler?: string
    cfgScale?: number
    steps?: number
    seed?: number
    Size?: string
    [k: string]: unknown
  } | null
  username?: string | null
  reactions?: number
}

export interface CivitaiResource {
  kind: 'lora' | 'checkpoint' | 'embedding'
  name?: string
  hash?: string | null
  weight?: number | null
  versionId?: number
  modelId?: number | null
  versionName?: string | null
  modelName?: string | null
  baseModel?: string | null
  // local model id used for it, null when missing
  local: string | null
  // local is another version of the same civitai model
  substitute: boolean
}

export interface CivitaiExampleParams {
  params: Partial<GenParams>
  resources: CivitaiResource[]
}

export interface CivitaiVersion {
  id: number
  name: string
  baseModel: string
  createdAt: string
  trainedWords: string[]
  files: CivitaiFile[]
  images: CivitaiImage[]
  downloadCount: number
  description: string | null
  installed: string | null
}

export interface CivitaiModel {
  id: number
  name: string
  type: string
  nsfw: boolean
  creator: { username: string; image: string | null } | null
  tags: string[]
  description: string | null
  stats: { downloadCount: number; thumbsUpCount: number; favoriteCount?: number; commentCount?: number }
  versions: CivitaiVersion[]
}

export interface CivitaiSearchQuery {
  query?: string
  types?: string
  sort?: 'Relevance' | 'Highest Rated' | 'Most Downloaded' | 'Newest'
  period?: 'AllTime' | 'Year' | 'Month' | 'Week' | 'Day'
  baseModels?: string
  nsfw?: boolean
  cursor?: string
  limit?: number
}

export interface CivitaiSearchResult {
  items: CivitaiModel[]
  nextCursor: string | null
}

export type HfCategory = '' | 'checkpoint' | 'lora' | 'vae' | 'text_encoder' | 'upscaler' | 'bbox' | 'segm' | 'embedding'

export interface HfSearchQuery {
  query?: string
  category?: HfCategory
  sort?: 'downloads' | 'likes' | 'trendingScore' | 'lastModified'
  cursor?: string
  limit?: number
}

export interface HfRepo {
  id: string
  author: string
  downloads: number
  likes: number
  lastModified: string | null
  gated: boolean
  tags: string[]
  // detected file kinds, detectors as 'bbox' / 'segm'
  kinds: string[]
  // files matching the searched category
  files: number
}

export interface HfFile {
  path: string
  size: number
  // null when the file type was not recognized
  kind: ModelKind | null
  sub: 'bbox' | 'segm' | null
  installed: boolean | null
}

export interface HfRepoDetail extends Omit<HfRepo, 'kinds' | 'files'> {
  sha: string | null
  readme: string
  files: HfFile[]
}

export interface HfSearchResult {
  items: HfRepo[]
  nextCursor: string | null
}

export type DownloadStatus = 'queued' | 'downloading' | 'paused' | 'done' | 'error' | 'cancelled'

// why a download failed; token ones link to the setting
export type DownloadErrorCode =
  | 'civitai_token'
  | 'civitai_denied'
  | 'hf_token'
  | 'hf_gated'
  | 'disk'
  | 'network'
  | 'not_found'
  | 'incomplete'
  | 'exists'
  | 'failed'

export interface Download {
  id: string
  name: string
  kind: ModelKind | 'asset'
  modelId: number
  versionId: number
  received: number
  total: number
  // bytes per second, smoothed
  speed: number
  // seconds left, null when unknown
  eta: number | null
  status: DownloadStatus
  error: string | null
  errorCode: DownloadErrorCode | null
  source?: 'civitai' | 'hf' | 'url'
  // hugging face repo id and file path
  repo?: string
  file?: string
  // the needed asset this file belongs to
  assetId: string | null
}

export type AssetGroup = 'base' | 'encoder' | 'preview' | 'detector' | 'upscaler' | 'bgremove'
// required: something is blocked without it; recommended: offered on first run; optional: library only
export type AssetTier = 'required' | 'recommended' | 'optional'
export type AssetStatus = 'installed' | 'missing' | 'downloading' | 'paused' | 'error'

export interface Asset {
  id: string
  name: string
  group: AssetGroup
  kind: ModelKind | 'asset'
  family: Family | null
  // bytes, all files together
  size: number
  // source page (hugging face, civitai, github)
  page: string
  license: string
  // downloaded along with it when missing
  needs: string[]
  tier: AssetTier
  reason: string | null
  status: AssetStatus
  skipped: boolean
  // local model id once installed (model kinds only)
  modelId: string | null
  // active / paused / failed download ids
  downloads: string[]
  // civitai file and no civitai token set
  tokenMissing: boolean
}

export interface AssetReport {
  items: Asset[]
  // no checkpoint installed
  firstRun: boolean
  // free bytes on the download drive, null when unknown
  free: number | null
  root: string
}

export interface AssetDownloadResult {
  downloads: Download[]
  errors: { id: string; message: string; code: DownloadErrorCode | string }[]
}

export type TagCategory = 0 | 1 | 3 | 4 | 5

export interface Tag {
  name: string
  category: TagCategory
  count: number
  aliases: string[]
  matchedAlias: string | null
}

export interface RelatedTag {
  name: string
  category: TagCategory | null
  count: number
}

export interface TagWiki {
  name: string
  category: TagCategory | null
  body: string
  otherNames: string[]
  url: string
}

export interface PromptSegment {
  text: string
  locked: boolean
  // boilerplate color key (see features/prompt/segcolor.ts), auto by content when missing
  color?: string
  // structured anima prompt section, unset means the plain prompt
  section?: PromptSection
}

export type PromptSection = 'quality' | 'subject' | 'artists' | 'prompt'

// a whole generate setup; params without prompt text, positive/negative segments only when withPrompt
export interface SavedConfig {
  id: string
  name: string
  family: Family
  params: Partial<GenParams>
  withPrompt: boolean
  positive: PromptSegment[] | null
  negative: PromptSegment[] | null
  createdAt: number
  updatedAt: number
}

export interface SavedPrompt {
  id: string
  name: string
  family: Family | null
  positive: PromptSegment[]
  negative: PromptSegment[]
  createdAt: number
  updatedAt: number
}

export interface Detection {
  label: string
  confidence: number
  bbox: [number, number, number, number]
  maskUrl: string | null
}

export interface UploadResult {
  id: string
  url: string
  width: number
  height: number
  params: GenParams | null
}

export interface Settings {
  lanEnabled: boolean
  // "****" when a password is set, "" when not; patch a plain value to set, "" to clear
  lanPassword: string
  // tls cert and key paths, https is used after a restart when both exist
  httpsCert: string
  httpsKey: string
  port: number
  modelRoots: string[]
  downloadRoot: string
  outputDir: string
  civitaiToken: string
  hfToken: string
  showNsfw: boolean
  autoIdentify: boolean
  previewEvery: number
  keepModelsLoaded: boolean
  lowVram: boolean
  // apple silicon only: layer streaming instead of per component offload, forced below 16 GB
  sequentialOffload: boolean
  // apple silicon only: anima dit runs on mlx instead of torch mps
  appleMlx: boolean
  nvidiaOptimizations: boolean
  // background removal model: 'toonout' (birefnet anime) or 'isnet'
  bgModel: string
  imageEditor: string
  customEditors: { name: string; path: string }[]
  // krea 2 prompt helper agent command (agent client protocol over stdio), '' = claude code acp adapter
  promptAgent: string
  // 'auto' installs updates when the queue is idle, 'notify' only offers them, 'off' never checks
  updates: 'auto' | 'notify' | 'off'
}

export interface UpdateCommit {
  sha: string
  subject: string
  date: number
}

export interface UpdateStatus {
  state: 'idle' | 'checking' | 'updating' | 'restarting'
  // short commit sha of the running install and its commit time (ms), null outside a git checkout
  version: string | null
  date: number | null
  branch: string | null
  // commits on the upstream branch not installed yet, newest first (at most 30 listed)
  behind: number
  commits: UpdateCommit[]
  checkedAt: number | null
  error: string | null
  // why this install can't update itself: not_git, no_git, no_upstream, local_changes, ahead
  blocked: string | null
  mode: Settings['updates']
}

export type PromptHelperMode = 'extend' | 'perfect'

export interface PromptHelperRequest {
  mode: PromptHelperMode
  prompt: string
  instruction?: string
  // words the rewrite must keep verbatim (lora triggers)
  keep?: string[]
  // locked boilerplate sent along so it is not repeated
  context?: string
  // output size, the agent composes for its aspect ratio
  width?: number
  height?: number
  // HelperStyle id steering the caption, 'random' picks one per request
  style?: string
}

// steering text for the prompt helper; built in ones are read only
export interface HelperStyle {
  id: string
  name: string
  text: string
  builtin: boolean
}

export type PromptHelperEvent =
  | { type: 'style'; id: string; name: string }
  | { type: 'status'; text: string }
  | { type: 'text'; text: string }
  | { type: 'done'; prompt: string }
  | { type: 'error'; message: string }

export interface ImageEditor {
  id: string
  name: string
  // added by hand in settings; path is only sent for these
  custom?: boolean
  path?: string | null
}

export interface EditorList {
  // false when the ui is opened from another device, editors only launch on the server machine
  local: boolean
  editors: ImageEditor[]
  current: string | null
}

export interface NetInfo {
  lanEnabled: boolean
  urls: string[]
  // torch device the server generates on, 'mps' is apple silicon
  device: 'cuda' | 'mps' | 'cpu'
  // server system ram in bytes
  memory: number
}

export interface AuthStatus {
  // a lan password is set and this client is not on the server machine
  required: boolean
  ok: boolean
}

export interface PushSubscriptionJson {
  endpoint: string
  keys: { p256dh: string; auth: string }
}

export interface FamilyInfo {
  family: Family
  defaults: GenParams
  samplers: string[]
  schedulers: string[]
  resolutions: [number, number][]
}

export interface Presets {
  families: Record<Family, FamilyInfo>
}

export interface PluginInfo {
  id: string
  name: string
  version: string
  description: string
  enabled: boolean
  loaded: boolean
  error: string | null
  // has a plugin.py
  backend: boolean
  // web entry file name, served from /api/plugins/{id}/web/
  web: string | null
  // changes whenever any plugin file changes
  rev: string
}

export interface Snapshot {
  queue: Job[]
  // the worker holds off starting queued jobs (the running one finishes)
  paused: boolean
  current: Progress | null
  recent: GalleryItem[]
  downloads: Download[]
  update: UpdateStatus
}

// sent once a second while a job runs; null when the platform can't tell
export interface SysStats {
  jobId: string
  // gpu utilization in percent
  gpu: number | null
  // unified = apple silicon, the gpu shares system ram
  vram: { used: number; total: number; unified: boolean } | null
  ram: { used: number; total: number }
}

export type WsMessage =
  | ({ type: 'snapshot' } & Snapshot)
  | { type: 'queue'; queue: Job[]; paused: boolean }
  | ({ type: 'progress' } & Progress)
  | ({ type: 'stats' } & SysStats)
  | { type: 'done'; job: Job }
  // assets: needed asset ids the job was missing
  | { type: 'error'; jobId: string; message: string; assets?: string[] }
  | { type: 'download'; download: Download }
  | { type: 'models_changed' }
  | ({ type: 'assets' } & AssetReport)
  | ({ type: 'identify' } & IdentifyState)
  | { type: 'model_defaults'; defaults: Record<string, ModelDefaults> }
  | { type: 'settings'; settings: Settings }
  | ({ type: 'update' } & UpdateStatus)
  // created or re-saved outside a job (external editor saves)
  | { type: 'gallery_item'; item: GalleryItem }
  | { type: 'grid'; grid: Grid }
  | { type: 'grid_removed'; id: string }
  | { type: 'plugins'; plugins: PluginInfo[] }
  // ctx.broadcast(event, data) from a plugin backend
  | { type: 'plugin'; plugin: string; event: string; data: unknown }
