import geopandas

points = geopandas.read_file("point.shp")
points["geometry"] = points.geometry.buffer(0.0001)
points.to_file("point_buffer_geopandas.shp")
