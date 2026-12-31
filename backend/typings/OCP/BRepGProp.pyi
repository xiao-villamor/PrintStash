from .GProp import GProp_GProps
from .TopoDS import TopoDS_Shape

class BRepGProp:
    @staticmethod
    def VolumeProperties_s(
        S: TopoDS_Shape,
        VProps: GProp_GProps,
        OnlyClosed: bool = False,
        SkipShared: bool = False,
        UseTriangulation: bool = False,
    ) -> None: ...
