// Signing for packaging/build_app.sh when a "Developer ID Application" certificate is in the keychain
// (electron-builder finds this script through "sign" in package.json). What it uses otherwise,
// @electron/osx-sign, codesigns every file of the bundle one by one -- .pyc, models and all, since
// anything that is not text passes for a binary there -- which is hours for a bundled Python
// runtime. Only Mach-O files need a signature of their own, the rest is sealed by the app's.
// So: those in parallel, then the nested frameworks and helper apps, then the app.
const { execFile, execFileSync } = require('child_process');
const fs = require('fs');
const path = require('path');

const fsp = fs.promises;
// Every codesign waits for a timestamp from Apple
const CONCURRENCY = parseInt(process.env.MAC_SIGN_CONCURRENCY, 10) || 8;
const MH_EXECUTE = 2;
const BUNDLES = ['.app', '.framework', '.xpc', '.appex', '.bundle', '.plugin', '.qlgenerator', '.service'];
// Entitlements are for executables: of a standalone binary or of a nested app, not of libraries and frameworks
const APPS = ['.app', '.xpc', '.appex'];

function exec(cmd, args) {
  return new Promise((resolve, reject) => {
    execFile(cmd, args, { maxBuffer: 16 * 1024 * 1024 }, (error, stdout, stderr) => {
      if (error) reject(new Error(`${cmd} ${args.join(' ')}\n${stderr || stdout || error.message}`));
      else resolve({ stdout, stderr });
    });
  });
}

// The timestamp service now and then refuses a request
async function codesign(args, attempt = 0) {
  try {
    await exec('codesign', args);
  } catch (error) {
    if (attempt >= 3) throw error;
    await new Promise(resolve => setTimeout(resolve, 1000 * 2 ** attempt));
    await codesign(args, attempt + 1);
  }
}

async function inParallel(items, task) {
  let next = 0;
  await Promise.all(Array.from({ length: Math.min(CONCURRENCY, items.length) }, async () => {
    while (next < items.length) await task(items[next++]);
  }));
}

async function readdir(dir) {
  try {
    return await fsp.readdir(dir);
  } catch {
    return [];
  }
}

// The Mach-O file type of a file, 2 for an executable; null for anything else (.pyc, models, Windows .exe)
async function machOFileType(file) {
  const handle = await fsp.open(file, 'r').catch(() => null);
  if (handle == null) return null;
  try {
    const header = Buffer.alloc(32);
    if ((await handle.read(header, 0, header.length, 0)).bytesRead < 16) return null;
    const be = [0xfeedface, 0xfeedfacf, 0xcafebabe, 0xcafebabf].includes(header.readUInt32BE(0));
    const u32 = offset => be ? header.readUInt32BE(offset) : header.readUInt32LE(offset);
    const magic = u32(0);
    if ([0xcafebabe, 0xbebafeca, 0xcafebabf, 0xbfbafeca].includes(magic)) {
      // A universal binary: the header of its first slice (Java .class files start with cafebabe too, but claim hundreds of slices)
      const slices = u32(4);
      if (slices < 1 || slices > 20) return null;
      const sliceOffset = magic === 0xcafebabf || magic === 0xbfbafeca
        ? Number(be ? header.readBigUInt64BE(16) : header.readBigUInt64LE(16))
        : u32(16);
      const slice = Buffer.alloc(16);
      if ((await handle.read(slice, 0, slice.length, sliceOffset)).bytesRead < 16) return null;
      const sliceMagic = slice.readUInt32BE(0);
      if (![0xfeedface, 0xfeedfacf, 0xcefaedfe, 0xcffaedfe].includes(sliceMagic)) return null;
      return sliceMagic === 0xfeedface || sliceMagic === 0xfeedfacf ? slice.readUInt32BE(12) : slice.readUInt32LE(12);
    }
    return [0xfeedface, 0xfeedfacf, 0xcefaedfe, 0xcffaedfe].includes(magic) ? u32(12) : null;
  } finally {
    await handle.close();
  }
}

// The executables codesign signs together with their bundle
async function bundleExecutables(bundle) {
  const ext = path.extname(bundle);
  if (ext === '.framework') {
    // Versions/<version>/<name> -- the top-level <name> is usually a symlink to it
    const name = path.basename(bundle, '.framework');
    const versions = path.join(bundle, 'Versions');
    return [path.join(bundle, name), ...(await readdir(versions)).map(version => path.join(versions, version, name))];
  }
  try {
    const name = execFileSync('plutil', ['-extract', 'CFBundleExecutable', 'raw', '-o', '-', path.join(bundle, 'Contents', 'Info.plist')],
      { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim();
    if (name) return [path.join(bundle, 'Contents', 'MacOS', name)];
  } catch {
    // No Info.plist: codesign will say so when it gets to the bundle
  }
  return [];
}

// The options are those electron-builder would pass to @electron/osx-sign
async function signMac(opts) {
  if (opts.platform === 'mas') throw new Error('sign-mac.js signs Developer ID builds only; remove "sign" in package.json for the Mac App Store');
  const app = path.resolve(opts.app);
  const started = Date.now();
  const bundles = [];            // nested frameworks and apps
  const withBundle = new Set();  // executables to sign with their bundle rather than on their own
  const files = [...(opts.binaries || [])];
  async function walk(dir) {
    for (const name of await fsp.readdir(dir)) {
      const file = path.join(dir, name);
      const stat = await fsp.lstat(file);
      if (stat.isSymbolicLink() || (opts.ignore && opts.ignore(file))) continue;
      if (stat.isDirectory()) {
        if (BUNDLES.includes(path.extname(file))) {
          bundles.push(file);
          for (const executable of await bundleExecutables(file)) withBundle.add(executable);
        }
        await walk(file);
      } else if (stat.isFile()) {
        // Left behind by an interrupted codesign
        if (file.endsWith('.cstemp')) await fsp.rm(file, { force: true });
        else files.push(file);
      }
    }
  }
  for (const executable of await bundleExecutables(app)) withBundle.add(executable);
  await walk(path.join(app, 'Contents'));

  const binaries = [];
  await inParallel(files, async file => {
    if (withBundle.has(file)) return;
    const type = await machOFileType(file);
    if (type != null) binaries.push({ file, entitlements: type === MH_EXECUTE });
  });

  const signArgs = (target, entitlements) => {
    const options = (opts.optionsForFile && opts.optionsForFile(target)) || {};
    const args = ['--force', '--sign', opts.identity];
    if (opts.keychain) args.push('--keychain', opts.keychain);
    if (options.requirements) {
      args.push(...(options.requirements.startsWith('=') ? [`-r${options.requirements}`] : ['--requirements', options.requirements]));
    }
    args.push(options.timestamp ? `--timestamp=${options.timestamp}` : '--timestamp');
    if (options.hardenedRuntime) args.push('--options', 'runtime');
    if (entitlements && options.entitlements) args.push('--entitlements', options.entitlements);
    return args.concat(options.additionalArguments || [], target);
  };

  console.log(`  • signing ${binaries.length} Mach-O files, ${bundles.length} nested bundles and the app (${path.basename(app)})`);
  await inParallel(binaries, async ({ file, entitlements }) => codesign(signArgs(file, entitlements)));

  // Inside out, so that a bundle's signature covers the ones it contains
  const depth = bundle => bundle.split(path.sep).length;
  const byDepth = new Map();
  for (const bundle of bundles) byDepth.set(depth(bundle), [...(byDepth.get(depth(bundle)) || []), bundle]);
  for (const [, group] of [...byDepth].sort((a, b) => b[0] - a[0])) {
    await inParallel(group, bundle => codesign(signArgs(bundle, APPS.includes(path.extname(bundle)))));
  }
  await codesign(signArgs(app, true));

  if (opts.strictVerify !== false) await exec('codesign', ['--verify', '--deep', '--strict', app]);
  console.log(`  • signed in ${Math.round((Date.now() - started) / 1000)}s`);
}

exports.default = signMac;
exports.sign = signMac;
