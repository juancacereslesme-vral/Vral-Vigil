# SPDX-License-Identifier: AGPL-3.0-only
"""vralc — compilador de VRAL.

Instalado con pip, los comandos son `vralc` (compiler.main) y
`vralc-calibrate` (calibrate.main). Los módulos se importan entre sí por
nombre plano (`from lexer import ...`) y cada uno añade su carpeta a
sys.path, así que también funcionan como scripts sueltos desde el repo.
"""
