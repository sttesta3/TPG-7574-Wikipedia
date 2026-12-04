import os
import signal
import asyncio
import logging
import traceback
import threading
import subprocess
from raft import Raft
from timer import Timer

MAESTROPORT = int(os.environ["MAESTROPORT"])
SERVICIOS = os.environ["SERVICIOS"]

LECTURA = 0
ESCRITURA = 1

LATIDO_MENSAJE = b'\x01'

import time
class Maestro:
    def __init__(self):
        self.raft = Raft()
        self.threadControl = None

        self.nodos: dict[str, Timer] = {}

        self.loop = None
        self.detener = asyncio.Event()


    async def reiniciarServicio(self, servicio):
        print(f"reinicio {servicio}")
        proc = await asyncio.create_subprocess_exec("docker", "restart", servicio)

        await proc.wait()
        conectado = False
        while not conectado:
            try:
                reader, writer = await asyncio.open_connection(servicio, MAESTROPORT)
                conectado = True
            except Exception as e:
                print(f"Sigue sin levantarse {servicio}")
                await asyncio.sleep(1)

        self.nodos[servicio].setearLatido(lambda: self.pedirLatido(servicio, writer, reader))
        

    async def pedirLatido(self, servicio, writer, reader):
        try:
            writer.write(LATIDO_MENSAJE)
            await writer.drain() 

            inicio = time.time()
            print(f"pido latido en {inicio} de {servicio}") 

            await asyncio.wait_for(reader.readexactly(1), timeout=3.0)
        
            fin = time.time()
            print(f"respuesta en {fin} de {servicio}")

            self.nodos[servicio].setearLatido(lambda: self.pedirLatido(servicio, writer, reader))

        except asyncio.TimeoutError:
            print(f"Timeout esperando latido de {servicio} en {time.time()}")
            await self.reiniciarServicio(servicio)
        except Exception as e:
            logging.debug(e)
            logging.debug(traceback.format_exc())
            await self.reiniciarServicio(servicio)
            return


    async def controlar(self):
        self.loop = asyncio.get_running_loop()

        for servicio in SERVICIOS.split(","):
            try:
                reader, writer = await asyncio.open_connection(servicio, MAESTROPORT)
                self.nodos[servicio] = Timer()
                asyncio.create_task(self.pedirLatido(servicio, writer, reader))
            except Exception as e:
                print(f"no se pudo conectar a {servicio}")
                logging.debug(e)
                asyncio.create_task(self.reiniciarServicio(servicio))
        
        await self.detener.wait()

        tareas = [tarea for tarea in asyncio.all_tasks() if tarea is not asyncio.current_task()]

        for tarea in tareas:
            tarea.cancel()

        await asyncio.gather(*tareas, return_exceptions=True)


    def iniciarControl(self, exLiderId: int):
        logging.info("soy lider")
        print("Soy lider")
        if exLiderId is not None:
            logging.debug("reinicio lider")
            subprocess.run(["docker", "restart", "maestro_"+str(exLiderId)], check=True)

        self.threadControl = threading.Thread(target=lambda: asyncio.run(self.controlar()), daemon=True)
        self.threadControl.start()

    
    def iniciar(self):
        self.raft.iniciarRaft(self.iniciarControl)

    
    def manejarSigterm(self) -> None:
        if self.loop is not None:
            self.loop.call_soon_threadsafe(self.detener.set)
        if self.threadControl is not None:
            self.threadControl.join()


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    maestro = Maestro()
    signal.signal(signal.SIGTERM, lambda signum, frame: maestro.manejarSigterm())
    maestro.iniciar()
    return 0


if __name__ == "__main__":
    main()
