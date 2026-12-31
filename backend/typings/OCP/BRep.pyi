from .Poly import Poly_Triangulation
from .TopLoc import TopLoc_Location
from .TopoDS import TopoDS_Face

class BRep_Tool:
    @staticmethod
    def Triangulation_s(
        theFace: TopoDS_Face, theLocation: TopLoc_Location, theMeshPurpose: int = 0
    ) -> Poly_Triangulation | None: ...
