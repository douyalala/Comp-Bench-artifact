#!/usr/bin/env python3
"""Fix 'too many template-parameter-lists' errors in old GCC source.

GCC 5.x sources used a non-standard C++ partial specialization pattern:
    template <>
    template <typename T>
    struct Foo <T, ...> { ... };

Modern g++ (11+) rejects this. The correct syntax is:
    template <typename T>
    struct Foo <T, ...> { ... };

This script removes the extraneous 'template <>' lines before partial
specializations in .h, .cc, and .c files under the given directory.
Only modifies files that actually have the pattern.
"""
import os
import re
import sys


def fix_file(filepath):
    with open(filepath, 'r', errors='replace') as f:
        content = f.read()

    original = content
    # Pattern: line with only "template <>" (+ optional whitespace)
    # followed by a line with "template <" that has template parameters
    content = re.sub(
        r'^(\s*)template\s*<>\s*\n(\s*template\s*<(?!>))',
        r'\2',
        content,
        flags=re.MULTILINE,
    )

    if content != original:
        with open(filepath, 'w') as f:
            f.write(content)
        return True
    return False


def main():
    gcc_dir = sys.argv[1] if len(sys.argv) > 1 else '/home/gcc/gcc'
    fixed = 0
    for root, dirs, files in os.walk(gcc_dir):
        for fn in files:
            if fn.endswith(('.h', '.cc', '.c')):
                path = os.path.join(root, fn)
                try:
                    if fix_file(path):
                        print(f'  Fixed: {path}')
                        fixed += 1
                except Exception as e:
                    print(f'  Error in {path}: {e}')
    if fixed:
        print(f'Fixed {fixed} files with template partial specialization syntax')
    else:
        print('No template syntax fixes needed')


if __name__ == '__main__':
    main()
