from .collections import IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher
from .TopAbs import TopAbs_ShapeEnum
from .TopoDS import TopoDS_Shape

class TopExp:
    @staticmethod
    def MapShapes_s(
        S: TopoDS_Shape,
        T: TopAbs_ShapeEnum,
        M: IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher,
    ) -> None: ...

class TopExp_Explorer:
    def __init__(self, S: TopoDS_Shape, ToFind: TopAbs_ShapeEnum) -> None: ...
    def More(self) -> bool: ...
    def Current(self) -> TopoDS_Shape: ...
    def Next(self) -> None: ...
