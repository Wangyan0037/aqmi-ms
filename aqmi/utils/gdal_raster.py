import os

from osgeo import gdal


GA_READONLY = gdal.GA_ReadOnly
GDT_BYTE = gdal.GDT_Byte
GDT_UINT16 = gdal.GDT_UInt16


def open_raster(path, access=GA_READONLY):
    if not os.path.exists(path):
        raise FileNotFoundError(f"Raster not found: {path}")

    dataset = gdal.Open(path, access)
    if dataset is None:
        raise RuntimeError(f"Unable to open raster: {path}")

    return dataset


def get_dataset_shape(dataset):
    return dataset.RasterXSize, dataset.RasterYSize, dataset.RasterCount


def get_raster_band(dataset, band_index):
    band = dataset.GetRasterBand(band_index)
    if band is None:
        raise RuntimeError(f"Raster band is unavailable: {band_index}")
    return band


def get_band_data_type(dataset, band_index=1):
    return get_raster_band(dataset, band_index).DataType


def get_band_nodata(band):
    return band.GetNoDataValue()


def read_band_array(band, xoff, yoff, xsize, ysize):
    return band.ReadAsArray(xoff, yoff, xsize, ysize)


def write_band_array(band, array, xoff, yoff):
    band.WriteArray(array, xoff, yoff)


def iter_row_blocks(height, chunk_size):
    for yoff in range(0, height, chunk_size):
        yield yoff, min(chunk_size, height - yoff)


def create_geotiff(path, width, height, bands, data_type, options=None):
    driver = gdal.GetDriverByName("GTiff")
    if driver is None:
        raise RuntimeError("GTiff driver is unavailable.")

    dataset = driver.Create(path, width, height, bands, data_type, options=options or [])
    if dataset is None:
        raise RuntimeError(f"Unable to create raster: {path}")

    return dataset


def copy_dataset_georeference(source_dataset, target_dataset):
    target_dataset.SetGeoTransform(source_dataset.GetGeoTransform())
    target_dataset.SetProjection(source_dataset.GetProjection())
