// @ts-nocheck -- Node built-ins are used only by this deterministic source audit.
import { readFileSync, readdirSync } from 'node:fs';
import { dirname, isAbsolute, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { expect, test } from 'vitest';

const OVERVIEW_ROOT = dirname(fileURLToPath(import.meta.url));
const FEATURES_ROOT = resolve(OVERVIEW_ROOT, '..');
const APP_ROOT = resolve(OVERVIEW_ROOT, '../../app');
const PAGES_ROOT = resolve(OVERVIEW_ROOT, 'pages');
const BOUNDARY = resolve(OVERVIEW_ROOT, 'overview-feature-boundary.ts');
const ROUTE = resolve(PAGES_ROOT, 'overview-page.tsx');

function productionFiles(directory: string): string[] {
  return readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const path = resolve(directory, entry.name);
    if (entry.isDirectory()) {
      return productionFiles(path);
    }
    return /\.(?:ts|tsx)$/.test(entry.name) &&
      !/\.(?:test|spec)\.(?:ts|tsx)$/.test(entry.name)
      ? [path]
      : [];
  });
}

function isInside(path: string, directory: string) {
  const pathFromDirectory = relative(directory, path);
  return (
    pathFromDirectory === '' ||
    (!pathFromDirectory.startsWith('..') && !isAbsolute(pathFromDirectory))
  );
}

function moduleSpecifiers(path: string) {
  const source = readFileSync(path, 'utf8');
  const pattern =
    /\b(?:import|export)\s+(?:type\s+)?(?:[^'\"]*?\s+from\s+)?['\"]([^'\"]+)['\"]/g;
  return Array.from(source.matchAll(pattern), (match) => match[1]);
}

function namedFunctionSpans(path: string) {
  const lines = readFileSync(path, 'utf8').split(/\r?\n/);
  const declarations = lines.flatMap((line, index) => {
    const match = line.match(
      /^(?:export\s+)?(?:async\s+)?function\s+([A-Za-z0-9_]+)\s*\(/,
    );
    return match ? [{ name: match[1], index }] : [];
  });
  const topLevelBoundaries = lines.flatMap((line, index) =>
    /^(?:(?:export|declare)\s+)?(?:async\s+)?(?:function|const|let|class|interface|type)\b/.test(
      line,
    )
      ? [index]
      : [],
  );
  return declarations.map(({ name, index }) => {
    const end =
      topLevelBoundaries.find((boundary) => boundary > index) ?? lines.length;
    return { name, lines: end - index };
  });
}

function resolveOverviewModule(importer: string, specifier: string) {
  const files = productionFiles(OVERVIEW_ROOT);
  const target = resolve(dirname(importer), specifier);
  return [
    target,
    `${target}.ts`,
    `${target}.tsx`,
    resolve(target, 'index.ts'),
    resolve(target, 'index.tsx'),
  ].find((candidate) => files.includes(candidate));
}

function dependencyCycle(graph: Map<string, string[]>) {
  const state = new Map<string, 'visiting' | 'visited'>();
  const stack: string[] = [];
  const visit = (node: string): string[] | null => {
    if (state.get(node) === 'visiting') {
      return [...stack.slice(stack.indexOf(node)), node];
    }
    if (state.get(node) === 'visited') return null;
    state.set(node, 'visiting');
    stack.push(node);
    for (const target of graph.get(node) ?? []) {
      const cycle = visit(target);
      if (cycle) return cycle;
    }
    stack.pop();
    state.set(node, 'visited');
    return null;
  };
  for (const node of graph.keys()) {
    const cycle = visit(node);
    if (cycle) return cycle;
  }
  return null;
}

test('overview production modules and named functions stay bounded', () => {
  const files = productionFiles(OVERVIEW_ROOT);
  const oversizedFiles = files
    .map((path) => ({
      path: relative(OVERVIEW_ROOT, path),
      lines: readFileSync(path, 'utf8').split(/\r?\n/).length,
    }))
    .filter(({ lines }) => lines > 800);
  const oversizedFunctions = files.flatMap((path) =>
    namedFunctionSpans(path)
      .filter(({ lines }) => lines > 350)
      .map(({ name, lines }) => ({
        path: relative(OVERVIEW_ROOT, path),
        name,
        lines,
      })),
  );

  expect(oversizedFiles).toEqual([]);
  expect(oversizedFunctions).toEqual([]);
});

test('overview keeps app imports at zero and cross-feature imports in one boundary', () => {
  const files = productionFiles(OVERVIEW_ROOT);
  const appImports = files.flatMap((path) =>
    moduleSpecifiers(path)
      .filter((specifier) => specifier.startsWith('.'))
      .map((specifier) => resolve(dirname(path), specifier))
      .filter((target) => isInside(target, APP_ROOT))
      .map(
        (target) =>
          `${relative(OVERVIEW_ROOT, path)} -> ${relative(APP_ROOT, target)}`,
      ),
  );
  const featureImports = files.flatMap((path) =>
    moduleSpecifiers(path)
      .filter((specifier) => specifier.startsWith('.'))
      .map((specifier) => ({
        specifier,
        target: resolve(dirname(path), specifier),
      }))
      .filter(
        ({ target }) =>
          isInside(target, FEATURES_ROOT) && !isInside(target, OVERVIEW_ROOT),
      )
      .map(({ specifier }) => ({ path, specifier })),
  );
  const boundaryViolations = featureImports
    .filter(
      ({ path, specifier }) =>
        path !== BOUNDARY || specifier.includes('/pages/'),
    )
    .map(
      ({ path, specifier }) =>
        `${relative(OVERVIEW_ROOT, path)} -> ${specifier}`,
    );

  expect(appImports).toEqual([]);
  expect(featureImports.length).toBeGreaterThan(0);
  expect(boundaryViolations).toEqual([]);
});

test('overview production modules remain acyclic and lower layers avoid pages', () => {
  const files = productionFiles(OVERVIEW_ROOT);
  const graph = new Map(
    files.map((path) => [
      path,
      moduleSpecifiers(path)
        .filter((specifier) => specifier.startsWith('.'))
        .flatMap((specifier) => {
          const target = resolveOverviewModule(path, specifier);
          return target && isInside(target, OVERVIEW_ROOT) ? [target] : [];
        }),
    ]),
  );
  const upwardPageImports = files
    .filter((path) => !isInside(path, PAGES_ROOT))
    .flatMap((path) =>
      moduleSpecifiers(path)
        .filter((specifier) => specifier.startsWith('.'))
        .map((specifier) => ({
          specifier,
          target: resolve(dirname(path), specifier),
        }))
        .filter(({ target }) => isInside(target, PAGES_ROOT))
        .map(
          ({ specifier }) => `${relative(OVERVIEW_ROOT, path)} -> ${specifier}`,
        ),
    );

  expect(
    dependencyCycle(graph)?.map((path) => relative(OVERVIEW_ROOT, path)) ?? [],
  ).toEqual([]);
  expect(upwardPageImports).toEqual([]);
});

test('overview keeps one thin route and one query workflow owner', () => {
  const files = productionFiles(OVERVIEW_ROOT);
  const routeSource = readFileSync(ROUTE, 'utf8');
  const queryOwners = files
    .filter((path) =>
      /\buse[A-Z][A-Za-z]+Query\s*\(/.test(readFileSync(path, 'utf8')),
    )
    .map((path) => relative(OVERVIEW_ROOT, path));

  expect(routeSource).toContain("createLazyRoute('/overview')");
  expect(routeSource).toContain('<OverviewWorkspace');
  expect(routeSource).not.toMatch(/\b(?:earlyTicket|account\.isLoading)\b/);
  expect(routeSource).not.toMatch(/\buse[A-Z][A-Za-z]+Query\s*\(/);
  expect(queryOwners).toEqual(['model/use-overview-page-controller.ts']);
});
