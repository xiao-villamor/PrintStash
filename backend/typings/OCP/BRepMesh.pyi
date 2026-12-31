from .TopoDS import TopoDS_Shape

class BRepMesh_IncrementalMesh:
    def __init__(
        self,
        theShape: TopoDS_Shape,
        theLinDeflection: float,
        isRelative: bool = False,
        theAngDeflection: float = 0.5,
        isInParallel: bool = False,
    ) -> None: ...
    def IsDone(self) -> bool: ...
