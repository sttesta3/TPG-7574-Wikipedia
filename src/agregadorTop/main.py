import os
import uuid
import signal
import logging
import traceback
import threading
from wal import Wal
from latido import Latido
from contadorEof import contadorEof
from middleware import MessageMiddlewareQueue
from protocolo.mensajesSistema import recvMensajeSistema, FinMensajeSistema, PalabrasLoteMensajeSistema, PalabrasMensajeSistema, Respuesta3MensajeSistema, ETAPA_AGREGADOR, origenGateway, ClienteMuertoMensajeSistema


MOMHOST = os.environ["MOMHOST"]
COLASUMTOP = os.environ["COLASUMTOP"]
COLATOPGLOBAL = os.environ["COLATOPGLOBAL"]
TOTALSUMTOP = int(os.environ["TOTALSUMTOP"])
COLARESPUESTAS = os.environ["COLARESPUESTAS"]
COLATOPPARCIAL = os.environ["COLATOPPARCIAL"]
TOTALTOPGLOBAL = int(os.environ["TOTALTOPGLOBAL"])

TOP_SIZE = 20
ID = os.environ["ID"]
LOTE = int(os.environ.get("LOTE",100))


class PalabrasPorIdioma:
    def __init__(self, palabras: dict[str,list] | None = None):
        self.palabras: dict[str, list] = {} if palabras is None else palabras

    def add(self, cantidad: int, lenguaje, palabra: str) -> bool:
        '''
        recibe lenguaje, palabra, cantidad 
        actualiza la lista de palabras y devuelve True para la PRIMERA detección de palabra compartida  
        '''
        duplicada = False
        actual = self.palabras.get(palabra, [0,[]]) # [conteo de apariciones de la palabra, [idioma] ]
        actual[0] += cantidad
        if not lenguaje in actual[1]:
            actual[1].append(lenguaje)
            # Nota: Esta pensado para dos idiomas 
            duplicada = len(actual[1]) == 2
        self.palabras[palabra] = actual
        return duplicada


    def mergeTop(self) -> dict[str, int]:
        result = {}
        for clave, valor in self.palabras.items():
            result[clave] = valor[0]
        return result


    def serialize(self) -> dict[str, list]:
        return self.palabras


class AgregadorTop:
    def __init__(self):
        self.colaRespuestas = MessageMiddlewareQueue(MOMHOST, COLARESPUESTAS)
        self.colaTopParcial = MessageMiddlewareQueue(MOMHOST, COLATOPPARCIAL + "_" + str(ID))
        self.colaTopGlobal = [MessageMiddlewareQueue(MOMHOST, COLATOPGLOBAL + "_" + str(i)) for i in range(TOTALTOPGLOBAL)]
         
        self.wal = Wal()
        self.clientes : dict[uuid.UUID, PalabrasPorIdioma] = {}
        self.contador = contadorEof(TOTALSUMTOP)


    def _procesarData(self, mensajes: PalabrasLoteMensajeSistema) -> None:
        mensaje = mensajes.mensajes[0]
        clienteId = mensajes.clienteId

        if clienteId not in self.clientes:
            self.clientes[clienteId] = PalabrasPorIdioma()

        duplicadas = []
        tanda = 0
        for clave, valor in mensaje.palabras.items():
            if self.clientes[clienteId].add(palabra=clave, cantidad=valor, lenguaje=mensaje.lenguaje):
                # Palabra duplicada.
                duplicadas.append(clave)
                if len(duplicadas) == LOTE:
                    idRespuesta = (ETAPA_AGREGADOR, int(ID), mensajes.secuencia, tanda)
                    mensaje_salida = Respuesta3MensajeSistema(clienteId, duplicadas, idRespuesta).aBytes()
                    self.colaRespuestas.send(mensaje_salida)
                    duplicadas = []
                    tanda += 1

        if len(duplicadas) > 0:
            idRespuesta = (ETAPA_AGREGADOR, int(ID), mensajes.secuencia, tanda)
            mensaje_salida = Respuesta3MensajeSistema(clienteId, duplicadas, idRespuesta).aBytes()
            self.colaRespuestas.send(mensaje_salida)


    def _top20(self, palabras: dict[str, int]) -> dict[str, int]:
        top = sorted(palabras.items(), key=lambda item: item[1], reverse=True)
        return dict(top[:TOP_SIZE])


    def _procesarEOF(self, mensaje: FinMensajeSistema) -> None:
        if self.contador.eofRecibido(mensaje.clienteId, mensaje.origen) and mensaje.clienteId in self.clientes:
            palabras = self.clientes.pop(mensaje.clienteId)
           
            mensaje_eof = FinMensajeSistema(mensaje.clienteId, origen=origenGateway(ETAPA_AGREGADOR, int(ID))).aBytes()
            self.colaRespuestas.send(mensaje_eof)

            nodo = mensaje.clienteId.int % TOTALTOPGLOBAL
            mensaje_top_global = PalabrasLoteMensajeSistema(mensaje.clienteId, [PalabrasMensajeSistema( palabras=self._top20(palabras.mergeTop()), url="", lenguaje=0)], int(ID)).aBytes()

            self.colaTopGlobal[nodo].send(mensaje_top_global)
            
            mensaje_eof = FinMensajeSistema(mensaje.clienteId, origen=int(ID)).aBytes()
            self.colaTopGlobal[nodo].send(mensaje_eof)

            self.contador.finalizar(mensaje.clienteId)


    def _abortarCliente(self, clienteId, bytes: bytes) -> None:
        self.clientes.pop(clienteId, None)
        for cola in self.colaTopGlobal:
            cola.send(bytes)
        self.contador.finalizar(clienteId)


    def _procesarMensaje(self, bytes: bytes):
        mensaje = recvMensajeSistema(bytes)
        if self.contador.yaFinalizado(mensaje.clienteId):
            logging.debug(f"Descarto mensaje de {mensaje.clienteId}: cliente ya finalizado")
        elif isinstance(mensaje, FinMensajeSistema):
            self._procesarEOF(mensaje)
        elif isinstance(mensaje, ClienteMuertoMensajeSistema):
            self._abortarCliente(mensaje.clienteId, bytes)
        elif self.contador.yaProcesado(mensaje.clienteId, mensaje.secuencia):
            logging.info(f"Descarto parcial {mensaje.secuencia} de {mensaje.clienteId}: duplicado")
        else:
            self._procesarData(mensaje)
            self.contador.procesado(mensaje.clienteId, mensaje.secuencia)


    def procesarMensaje(self, bytes, ack, nack):
        try:
            
            self.wal.guardarMensaje(bytes)
            self._procesarMensaje(bytes)
            
            if self.wal.tiempoDeCheckpoint():
                self.wal.guardarEstado(self.clientes, self.contador.state())
            ack()
        except Exception as e:
            logging.error(e)
            logging.error(traceback.format_exc())
            nack()


    def _recuperarse(self):
        try:
            estado, contador = self.wal.recuperarEstadoPromedio() #se utiliza el de promedio porque lo trae "como esta"
            self.clientes = {uuid.UUID(clienteId): PalabrasPorIdioma(palabras) for clienteId, palabras in estado.items()}
            self.contador.load_state(contador)

            for logBytes in self.wal.recuperarMensajes():
                self._procesarMensaje(logBytes)
                
        except Exception as e:
            logging.error(e)
            logging.error(traceback.format_exc())


    def iniciar(self):        
        latido = Latido(self.colaTopParcial.connection)
        thread_latido = threading.Thread(target=latido.start, daemon=True)
        thread_latido.start()

        self._recuperarse()

        self.colaTopParcial.start_consuming(self.procesarMensaje)
        self._close_connections()
        thread_latido.join()


    def manejarSigterm(self) -> None:
        self.colaTopParcial.remote_stop()


    def _close_connections(self):
        self.colaTopParcial.close()
        self.colaRespuestas.close()
        for cola in self.colaTopGlobal:
            cola.close()



def main() -> int:
    logging.basicConfig(level=logging.INFO)
    agregadorTop = AgregadorTop()
    signal.signal(signal.SIGTERM, lambda signum, frame: agregadorTop.manejarSigterm())
    agregadorTop.iniciar()
    return 0


if __name__ == "__main__":
    main()
