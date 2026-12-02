import {build} from 'esbuild';
import {fileURLToPath} from 'node:url';
import {readFile} from 'node:fs/promises';
const root=fileURLToPath(new URL('../',import.meta.url));
const license=await readFile(root+'ui/auth_bridge.LICENSE.txt','utf8');
await build({entryPoints:[root+'ui/auth_bridge.js'],outfile:root+'ui/auth_bridge.bundle.js',
    nodePaths:[fileURLToPath(new URL('./node_modules',import.meta.url))],bundle:true,
    format:'esm',platform:'browser',minify:true,legalComments:'eof',banner:{js:'/*!\n'+license+'\n*/'}});
