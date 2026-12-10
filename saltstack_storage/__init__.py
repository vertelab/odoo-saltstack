# Copyright (C) 2026 Vertel Sverige AB (<https://vertel.se>).

from . import models

# Testerna importeras INTE här (2026-12-10, T/12748).
#
# `from . import tests` laddar `odoo.tests.common` vid modulladdning, och den
# loggar ERROR när den importeras utanför testläge:
#
#   ERROR odoo.tests.common: Importing test framework, avoid importing from
#   business modules and when not running in test mode
#
# Felet var kosmetiskt men fick `checkmodule` att fälla på tjänsteomstarten
# ("Job for odoo.service failed") — en deploy såg trasig ut trots att
# uppgraderingen hade gått igenom. Odoos egen testladdare hittar filerna i
# `tests/` utan en explicit import; den enda effekten av raden var den här
# ERROR-raden.
