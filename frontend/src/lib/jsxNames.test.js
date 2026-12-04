import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readdirSync, readFileSync } from 'node:fs'
import { join, relative } from 'node:path'
import { fileURLToPath } from 'node:url'

// Guarda contra o componente usado sem import: o Extrato quebrou por um mes
// porque WaitingItems.jsx usava o icone CheckCheck sem importar (a build do Vite
// nao reclama, so a tela cai quando o trecho renderiza). Aqui, todo nome com
// letra maiuscula usado como tag JSX (<Nome, <Nome.) ou como icon={Nome} tem de
// ser importado ou declarado no proprio arquivo.

const SRC = fileURLToPath(new URL('..', import.meta.url))

function jsxFiles(dir) {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = join(dir, entry.name)
    if (entry.isDirectory()) return entry.name === 'node_modules' ? [] : jsxFiles(full)
    return entry.name.endsWith('.jsx') ? [full] : []
  })
}

function stripComments(source) {
  return source.replace(/\/\*[\s\S]*?\*\//g, ' ').replace(/(^|[^:'"`])\/\/.*$/gm, '$1')
}

export function usedNames(source) {
  const names = new Set()
  for (const match of source.matchAll(/<([A-Z][A-Za-z0-9_]*)[\s./>]/g)) names.add(match[1])
  for (const match of source.matchAll(/\bicon=\{([A-Z][A-Za-z0-9_]*)\}/g)) names.add(match[1])
  return names
}

export function declaredNames(source) {
  const names = new Set()
  // import X, { A, B as C } from '...' / import * as X from '...'
  for (const match of source.matchAll(/import\s+([^'"]+?)\s+from\s+['"]/g)) {
    for (const part of match[1].replace(/[{}*]/g, ',').split(',')) {
      const name = part.trim().split(/\bas\s+/).pop().trim()
      if (name) names.add(name)
    }
  }
  for (const match of source.matchAll(/\b(?:function|const|let|var|class)\s+([A-Z][A-Za-z0-9_]*)/g)) names.add(match[1])
  // Desestruturacao: ({ icon: Icon }), { as: Tag = 'div' }, const { A, B } = ...
  for (const match of source.matchAll(/[\w\]]\s*:\s*([A-Z][A-Za-z0-9_]*)\s*(?=[,}=])/g)) names.add(match[1])
  for (const match of source.matchAll(/(?:const|let|var)\s*\{([^}]*)\}\s*=/g)) {
    for (const part of match[1].split(',')) {
      const name = part.split(/[:=]/).pop().trim()
      if (/^[A-Z]/.test(name)) names.add(name)
    }
  }
  return names
}

export function missingNames(source) {
  const clean = stripComments(source)
  const declared = declaredNames(clean)
  return [...usedNames(clean)].filter((name) => !declared.has(name)).sort()
}

test('a regra acha o icone sem import (o caso do CheckCheck)', () => {
  const source = "import { X } from 'lucide-react'\nexport default () => <Button icon={CheckCheck}><X /></Button>"
  assert.deepEqual(missingNames(source), ['Button', 'CheckCheck'])
})

test('a regra aceita import, alias, declaracao e desestruturacao', () => {
  const source = [
    "import React, { Fragment as Frag } from 'react'",
    "import * as Icons from 'lucide-react'",
    'function Row({ icon: Icon, as: Tag = "div" }) { return <Tag><Icon /></Tag> }',
    'const Box = () => <Frag><Icons.Plus /><React.Fragment /></Frag>',
    '// <Fantasma /> num comentario nao conta',
    'export default () => <Box><Row /></Box>',
  ].join('\n')
  assert.deepEqual(missingNames(source), [])
})

test('todo componente usado nas telas foi importado ou declarado', () => {
  const files = jsxFiles(SRC)
  assert.ok(files.length > 20, `poucos .jsx achados: ${files.length}`)
  const problems = files
    .map((file) => [relative(SRC, file), missingNames(readFileSync(file, 'utf8'))])
    .filter(([, missing]) => missing.length)
    .map(([file, missing]) => `${file}: ${missing.join(', ')}`)
  assert.deepEqual(problems, [])
})
