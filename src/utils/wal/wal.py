import os
import json 
import uuid
import logging
from abc import ABC
from collections.abc import Iterator

PATH_MSG = "/states/mensajes"
PATH_LOG = "/states/wal_log"
PATH_EST = "/states/estado"
PATH_CTD = "/states/contador"
PATH_EST_TMP = f"{PATH_EST}_TMP"
PATH_CTD_TMP = f"{PATH_CTD}_TMP"

MENSAJES_PARA_CHECKPOINT = 10

BEGINCKPT = b'\x00'
TMPCKPT = b'\x01'
ENDCKPT = b'\x02'


class Wal(ABC):
    def __init__(self) -> None:
        self.log_f = open(PATH_LOG,"ab")
        self.mensajes = open(PATH_MSG,"ab")
        self.cuenta_mensajes = 0


    def estadoTemporalAPermanente(self):
        os.replace(PATH_EST_TMP,PATH_EST)
        os.replace(PATH_CTD_TMP,PATH_CTD)


    def guardarEstado(self, state: dict, state_contador: list):
        self.log_f.write(BEGINCKPT)

        self._dump_state(file=PATH_EST_TMP, content=state)
        self._dump_state(file=PATH_CTD_TMP, content=state_contador)

        self.log_f.write(TMPCKPT)

        self.estadoTemporalAPermanente()

        with open(PATH_MSG,"w") as f:
            f.truncate(0)

        self.log_f.write(ENDCKPT)
        
        self.cuenta_mensajes = 0


    def recuCkpt(self):
        with open(PATH_LOG, "rb") as f:
            if os.fstat(f.fileno()).st_size == 0:
                return
            
            f.seek(-1, os.SEEK_END)
            if f.read(1) == TMPCKPT:
                if os.path.exists(PATH_EST_TMP) and os.path.exists(PATH_CTD_TMP):
                    self.estadoTemporalAPermanente()
                    with open(PATH_MSG,"w") as f:
                        f.truncate(0)

                elif os.path.exists(PATH_CTD_TMP) and not os.path.exists(PATH_EST_TMP):
                    os.replace(PATH_CTD_TMP,PATH_CTD)
                    with open(PATH_MSG,"w") as f:
                        f.truncate(0)

                else:
                    with open(PATH_MSG,"w") as f:
                        f.truncate(0)

            self.log_f.write(ENDCKPT)
        
            

    def _dump_state(self,file: str, content: dict | list) :
        with open(file,"w") as f:
            f.write(json.dumps(self._normalize_keys(content), ensure_ascii=False, separators=(",", ":")))
            f.flush()
            os.fsync(f.fileno())


    def _normalize_keys(self, content):
        if isinstance(content, dict):
            return {str(k) if isinstance(k, uuid.UUID) else k: self._normalize_keys(v) for k, v in content.items()}
        elif isinstance(content, list) or isinstance(content, set):
            return [self._normalize_keys(item) for item in content]
        elif isinstance(content, uuid.UUID):
            return str(content)
        elif not isinstance(content, str) and not isinstance(content, int) and not isinstance(content, set):
            return content.serialize()
        return content


    def recuperarEstado(self) -> list[dict,list]:
        self.recuCkpt()
        try:
            with open(PATH_EST,"r") as f:
                non_normalized_state = json.loads(f.read())

                state = {
                    uuid.UUID(cliente_id): {
                        int(lenguaje): palabras
                        for lenguaje, palabras in lenguajes.items()
                    } if isinstance(lenguajes, dict) else lenguajes
                    for cliente_id, lenguajes in non_normalized_state.items()
                }
            with open(PATH_CTD,"r") as f:
                contador_state = json.loads(f.read())
            return [state, contador_state]
        except FileNotFoundError:
            return [{},[]]
        except Exception as e:
            logging.error(e)
            logging.error(non_normalized_state)
            raise e


    def recuperarEstadoJoin(self) -> list[dict, list]:
        self.recuCkpt()
        non_normalized_state, contador_state = self.recuperarEstadoPromedio()        
        state = {
            uuid.UUID(cliente_id): top for cliente_id, top in non_normalized_state.items() 
        }
        return [state, contador_state]


    def recuperarEstadoPromedio(self) -> list[dict,list]: 
        self.recuCkpt()
        try:
            with open(PATH_EST,"r") as f:
                state = json.loads(f.read())
            with open(PATH_CTD,"r") as f:
                contador_state = json.loads(f.read())
            return [state, contador_state]
        except FileNotFoundError:
            return [{},[]]
        except Exception as e:
            logging.error(e)
            raise e
 

    def guardarMensaje(self, mensaje: bytes) -> None:
        self.mensajes.write(len(mensaje).to_bytes(4, byteorder="big"))
        self.mensajes.write(mensaje)

        self.mensajes.flush()
        os.fsync(self.mensajes.fileno())

        self.cuenta_mensajes += 1


    def recuperarMensajes(self) -> Iterator[bytes]:
        with open(PATH_MSG, "rb") as log:
            while True:
                header = log.read(4)

                if not header:
                    break
                
                if len(header) != 4:
                    raise IOError("Header incompleto en WAL")

                largo = int.from_bytes(header, byteorder="big")

                if largo <= 0:
                    raise IOError("Longitud inválida en WAL")

                msg = log.read(largo)

                if len(msg) != largo:
                    raise IOError("Mensaje incompleto en WAL")

                yield msg
    

    def tiempoDeCheckpoint(self) -> bool:
        return self.cuenta_mensajes >= MENSAJES_PARA_CHECKPOINT
