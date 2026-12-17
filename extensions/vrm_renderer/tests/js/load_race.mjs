// Runs the viewer's REAL loadVRM / loadDefaultAnimations / refreshModels (cut out of vrm-viewer.mjs by
// brace matching) against fake loaders, to check that overlapping avatar loads leave the NEWEST model
// in the scene. Usage: node load_race.mjs <path-to-vrm-viewer.mjs> ; prints JSON.
import fs from 'fs';
import vm from 'vm';

const src = fs.readFileSync(process.argv[2], 'utf8');

function cut(signature) {
  const start = src.indexOf(signature);
  if (start < 0) throw new Error('not found: ' + signature);
  let i = src.indexOf('{', src.indexOf(')', start));
  let depth = 0, inStr = null, esc = false, lineC = false, blockC = false;
  for (; i < src.length; i++) {
    const c = src[i], n = src[i + 1];
    if (lineC) { if (c === '\n') lineC = false; continue; }
    if (blockC) { if (c === '*' && n === '/') { blockC = false; i++; } continue; }
    if (inStr) {
      if (esc) { esc = false; continue; }
      if (c === '\\') { esc = true; continue; }
      if (c === inStr) inStr = null;
      continue;
    }
    if (c === '/' && n === '/') { lineC = true; continue; }
    if (c === '/' && n === '*') { blockC = true; continue; }
    if (c === '"' || c === "'" || c === '`') { inStr = c; continue; }
    if (c === '{') depth++;
    if (c === '}') { depth--; if (depth === 0) return src.slice(start, i + 1); }
  }
  throw new Error('unbalanced: ' + signature);
}

// ---- fakes ------------------------------------------------------------------------------------
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const events = [];
const sceneChildren = [];
const scene = { add: (o) => { sceneChildren.push(o); events.push('add:' + o.__name); }, remove: (o) => { const k = sceneChildren.indexOf(o); if (k >= 0) sceneChildren.splice(k, 1); } };

function makeVrm(name) {
  const node = { name, rotation: { y: 0 }, position: { set() {} }, visible: false, children: [], traverse() {}, updateMatrixWorld() {}, __name: name, getWorldPosition() { return { x: 0, y: 0, z: 0 }; } };
  return { scene: node, meta: { metaVersion: '1' }, humanoid: { getRawBoneNode: () => null, getNormalizedBoneNode: () => null }, lookAt: { faceFront: { set() {} } }, expressionManager: null, update() {} };
}
// model files: the old one is big and slow, the new one small and fast
const LOAD_MS = { '/skins/temp/old.vrm': 120, '/skins/temp/new.vrm': 10 };
const ANIM_MS = { old: 400, new: 10 };
const loader = {
  async loadAsync(url) {
    const key = url.split('?')[0];
    await sleep(LOAD_MS[key] ?? 5);
    const vrm = makeVrm(key.includes('old') ? 'old' : 'new');
    return { scene: vrm.scene, userData: { vrm } };
  },
};
let currentVRM = null, currentModel = null, animationHandler = null;
class AnimationHandler {
  constructor(mixer, vrm) { this.vrm = vrm; }
  resetBootstrapState() {}
  async _ensureBaseIdle() { await sleep(ANIM_MS[this.vrm.scene.name]); }
  async preloadAllAnimations() { await sleep(ANIM_MS[this.vrm.scene.name]); }
  async startAction() {}
  applyAnimationState() {}
  async preloadAnimation() {}
}
const activeByCall = []; // what /api/vrm/active answers, one per call
const fetchFn = async (url, opts) => {
  if (String(url).startsWith('/api/vrm/active')) {
    const a = activeByCall.shift();
    await sleep(a.delay || 0);
    return { ok: true, json: async () => ({ name: a.name, url: a.url }), headers: { get: () => '' }, status: 200, statusText: 'OK' };
  }
  return { ok: true, status: 200, headers: { get: () => '', entries: () => [] }, json: async () => ({})};
};

const sandbox = {
  console: process.env.VERBOSE ? console : { log() {}, warn() {}, error() {}, info() {}, debug() {} },
  setTimeout, clearTimeout, Promise, Date, JSON, Math, Object, Array, Number, String, Boolean, Error, Map, Set, Symbol, Reflect,
  window: { location: { href: 'http://x/' }, __synthRaycastTargets: [] }, document: {},
  fetch: fetchFn, loader, blobLoader: loader, scene, AnimationHandler,
  VRM: { from: async () => null }, VRMUtils: { deepDispose() { events.push('dispose'); } },
  setStatus() {}, clearVRM() { sceneChildren.length = 0; events.push('clear'); },
  _hideVrmLoadingOverlay() {}, _resetSummoningBootstrapCaches() {},
  _fetchFreshSummoningState: async () => ({ state: 'idle' }), _applyFreshSummoningFaceValues() {},
  __synthFacesMinusZ: () => false, __synthNeutralGaze: {}, __synthLookAtTarget: null, pendingAnimationCommands: [],
  get currentVRM() { return currentVRM; }, set currentVRM(v) { currentVRM = v; },
  get currentModel() { return currentModel; }, set currentModel(v) { currentModel = v; },
  get animationHandler() { return animationHandler; }, set animationHandler(v) { animationHandler = v; },
  currentMixer: null,
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);

const code = `with (__p) {
let __synthVrmLoadSeq = 0; let __synthRefreshSeq = 0;
${cut('async function loadVRM(')}
${cut('async function loadDefaultAnimations(')}
${cut('async function refreshModels(')}
globalThis.__fns = { loadVRM, refreshModels };
}`;

// Free identifiers the real functions touch that are not faked above resolve to a harmless stub (a
// callable that returns itself); known fakes and JS builtins resolve to themselves.
const stub = () => new Proxy(function () {}, { get: (t, k) => (k === 'then' ? undefined : k === Symbol.toPrimitive ? () => 0 : stub()), apply: () => stub(), construct: () => stub() });
const scope = new Proxy(sandbox, {
  has: (t, k) => typeof k === 'string' && !['undefined', 'NaN', 'Infinity', 'globalThis', 'arguments'].includes(k),
  get: (t, k) => (k === Symbol.unscopables ? undefined : k in t ? t[k] : k in globalThis ? globalThis[k] : stub()),
  set: (t, k, v) => { t[k] = v; return true; },
});
sandbox.__p = scope;
vm.runInContext(code, sandbox);
const call = (fn, ...args) => fn(...args);

// scenario: after an upload the page refreshes (active is still the OLD big model), then after the
// activation it refreshes again (active is the NEW small one)
activeByCall.push({ name: 'old.vrm', url: '/skins/temp/old.vrm' }, { name: 'new.vrm', url: '/skins/temp/new.vrm', delay: 0 });
const { refreshModels } = sandbox.__fns;
const first = call(refreshModels);
await sleep(Number(process.env.SECOND_AT || 20));
const second = call(refreshModels);
await Promise.all([first, second]);
await sleep(700);
console.log(JSON.stringify({ shown: sceneChildren.map((o) => o.__name), currentModel, events }));
