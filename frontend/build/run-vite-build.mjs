// Build the page into an explicit output directory.
//
// The desktop build calls this instead of `vite build`, for two reasons:
//
//   1. the output directory is a new directory for each build run, so the earlier
//      frontend/dist can never be emptied or overwritten by a later build;
//   2. the project configuration is loaded once, here, with an explicitly chosen
//      loader, and handed to Vite as an inline config (`configFile: false`).
//
// The loader choice is not cosmetic. `loadConfigFromFile` takes a sixth argument,
// `configLoader`, and in Vite 8.3.4 it defaults to "bundle": that branch bundles the
// config, writes it to a temporary file and unlinks it in a `finally` block. Leaving
// the argument out therefore picks the one path that creates and removes a temporary
// file, and the later `configFile: false` cannot undo it. Passing "runner" selects the
// variant that imports the config through Vite's runner instead, so staging a build
// does not write a temporary configuration at all. "native" is deliberately not used:
// it cannot import a .ts config without a loader.
//
// `emptyOutDir: false` is explicit on purpose: the output directory is created fresh
// for this run, so nothing needs emptying, and an option left to its default could
// empty a directory that was not created by this run.
//
// Usage: node build/run-vite-build.mjs <output-dir> <cache-dir>
import { fileURLToPath } from 'node:url'

import { build, loadConfigFromFile } from 'vite'

// "bundle" (the default) writes and removes a temporary config file; "runner" does not.
const CONFIG_LOADER = 'runner'

const [outDir, cacheDir] = process.argv.slice(2)
if (!outDir || !cacheDir) {
  console.error('usage: node build/run-vite-build.mjs <output-dir> <cache-dir>')
  process.exit(2)
}

const projectRoot = fileURLToPath(new URL('../', import.meta.url))
const configPath = fileURLToPath(new URL('../vite.config.ts', import.meta.url))

const loaded = await loadConfigFromFile(
  { command: 'build', mode: 'production' },
  configPath,
  projectRoot,
  undefined,
  undefined,
  CONFIG_LOADER,
)
if (!loaded) {
  console.error(`vite configuration could not be loaded: ${configPath}`)
  process.exit(2)
}

const result = await build({
  ...loaded.config,
  configFile: false,
  cacheDir,
  build: {
    ...(loaded.config.build ?? {}),
    outDir,
    emptyOutDir: false,
  },
})

const outputs = Array.isArray(result) ? result : [result]
const chunks = outputs.reduce((total, output) => total + (output?.output?.length ?? 0), 0)
console.log(JSON.stringify({
  event: 'frontend-built',
  outDir,
  cacheDir,
  config: configPath,
  chunks,
}))
