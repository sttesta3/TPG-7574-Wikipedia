import asyncio
import random

PISO_MINIMO=1000

class Timer():
    def __init__(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.timer = None

    
    def _setear(self, min, max, fn):
        if self.timer is not None:
            self.timer.cancel()

        self.timer = self.loop.call_later(random.randint(min, max) / 1000,  lambda: asyncio.create_task(fn()))
    

    def setearLatido(self, fn):
        self._setear(900, 1500, fn)

    def setearLargo(self, fn):
        self._setear(PISO_MINIMO * 10, PISO_MINIMO * 20, fn)


    def setearMedio(self, fn):
        self._setear(PISO_MINIMO * 3, PISO_MINIMO * 6, fn)
        

    def setearCorto(self, fn):
        self._setear(PISO_MINIMO, PISO_MINIMO * 2, fn)


    def cancelar(self):
        if self.timer is not None:
            self.timer.cancel()
        self.timer = None
