from django.http import JsonResponse

from .converters.atlas_converter import AtlasConverter
from .sources.openRAN_gateway import getDataFromGateway


def getAtlasFromOpenRANGateway(request):
    openRANData = getDataFromGateway()
    atlas = AtlasConverter.openRANKongDataToATLAS(openRANData)
    return JsonResponse({"atlas": atlas}, safe=False)
