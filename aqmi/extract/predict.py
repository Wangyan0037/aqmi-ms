import sys
import cv2
from pathlib import Path
import torch
import torch.backends.cudnn
from torch.utils.data import DataLoader, Dataset
import torch.nn.functional as F
from torchvision import transforms
from PIL import Image
import numpy as np
import shutil
import re
import os
import subprocess
import tempfile
import time
from skimage import io
from shutil import rmtree
import warnings
from aqmi.config import Config
from osgeo import gdal, ogr, osr
from skimage.morphology import remove_small_holes, remove_small_objects
from scipy import ndimage
try:
    from rtree import index as rtree_index
except ImportError:
    rtree_index = None
from aqmi.log import get_logger

from shapely.geometry import Polygon

logger = get_logger(__name__)

os.environ["CUDA_VISIBLE_DEVICES"] = "0"
gdal.DontUseExceptions()
gdal.PushErrorHandler('CPLQuietErrorHandler')
warnings.filterwarnings("ignore")

config = Config.get_config()
model_config = config.model
base_path = config.base_path

MODEL_DRY_LAND_PATH = None
FIX_TIFF = False
SMOOTH_ENABLED = True
CHAIKIN_ITERATIONS = 1
MIN_AREA_THRESHOLD = 200
FIELD_TYPE = "\u65f1\u7530"
MAX_AREA_MU = 2000
VERBOSE_OUTPUT = False
SHOW_PROGRESS = False
SHOW_STATISTICS = True
ENABLE_COORDINATE_PROJECTION = True

# 地块提取模型输入分辨率（米/像素）：正射原始分辨率（厘米级）先降采样到该分辨率再推理
EXTRACT_TARGET_RES_M = 3.0

# CGCS2000 3 度带 EPSG 映射常量（中央子午线 75°E..135°E 对应 EPSG 4534..4554）
CGCS2000_3DEG_CM_EPSG_START = 4534
CGCS2000_3DEG_CM_MIN_LONGITUDE = 75
CGCS2000_3DEG_CM_MAX_LONGITUDE = 135

CROP_SIZE = 3000
PADDING_SIZE = 500
USE_STREAMING = True
USE_DIRECT_INFERENCE = True
MAX_PIXELS_FOR_SMALL_OBJECT_REMOVAL = 50_000_000
# Temporary tiles are stored under the script directory.
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
TEMP_DIR = os.path.join(SCRIPT_DIR, 'temp_pic')
SUPPORTED_EXTENSIONS = ('.tif', '.tiff')
SHAPEFILE_ENCODING = "UTF-8"

# External override support (compatible with predict0318 platform integration)
MODEL_PATH = None
SHOW_POSTPROCESS_PROGRESS = True


def _set_shapefile_encoding_options():
    gdal.SetConfigOption("GDAL_FILENAME_IS_UTF8", "YES")
    gdal.SetConfigOption("SHAPE_ENCODING", SHAPEFILE_ENCODING)
    gdal.SetConfigOption("GDAL_DATA_ENCODING", SHAPEFILE_ENCODING)


def _create_shapefile_layer(driver, shapefile_path, layer_name, srs):
    _set_shapefile_encoding_options()
    ds = driver.CreateDataSource(shapefile_path)
    if ds is None:
        return None, None

    layer_options = [f"ENCODING={SHAPEFILE_ENCODING}"]
    layer = ds.CreateLayer(layer_name, srs, ogr.wkbPolygon, layer_options)
    if layer is None:
        ds.Destroy()
        return None, None

    return ds, layer


def _write_shapefile_cpg(shapefile_path):
    cpg_path = os.path.splitext(shapefile_path)[0] + ".cpg"
    with open(cpg_path, "w", encoding="ascii") as cpg_file:
        cpg_file.write(SHAPEFILE_ENCODING)


def _close_gdal_dataset(ds):
    if ds is None:
        return

    close = getattr(ds, "Close", None)
    if callable(close):
        close()
        return

    destroy = getattr(ds, "Destroy", None)
    if callable(destroy):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            destroy()


def _finalize_shapefile(ds, shapefile_path):
    _close_gdal_dataset(ds)
    _write_shapefile_cpg(shapefile_path)


def _clean_path(path):
    if path is None:
        return None

    path = path.strip().strip('"').strip("'")
    if not path:
        return None

    return os.path.expandvars(os.path.expanduser(path))


def _resolve_model_path(env_name, configured_path, default_filename):
    env_path = _clean_path(os.environ.get(env_name))
    if env_path:
        return env_path

    config_path = _clean_path(configured_path)
    if config_path:
        return config_path

    return os.path.join(base_path, default_filename)


def _load_model(model_path):
    try:
        return torch.jit.load(model_path, map_location='cpu')
    except (RuntimeError, ValueError, OSError):
        return torch.load(model_path, map_location='cpu', weights_only=False)


def _setup():
    global MODEL_DRY_LAND_PATH
    dry_land_config_path = model_config.dry_land_model_path if model_config else None

    MODEL_DRY_LAND_PATH = _resolve_model_path(
        'MODEL_DRY_LAND_PATH',
        dry_land_config_path,
        'Model-dry_land.pt'
    )


def analyze_coordinate_system(proj_wkt):
    try:
        srs = osr.SpatialReference()
        srs.ImportFromWkt(proj_wkt)
        
        is_geographic = srs.IsGeographic()
        
        if srs.IsProjected():
            proj_name = srs.GetAttrValue('PROJCS')
        elif srs.IsGeographic():
            proj_name = srs.GetAttrValue('GEOGCS')
        else:
            proj_name = "unknown"
        
        unit_name = srs.GetAttrValue('UNIT')
        unit_value = srs.GetLinearUnits()
        
        epsg_code = None
        try:
            epsg_code = srs.GetAuthorityCode('PROJCS')
            if not epsg_code:
                epsg_code = srs.GetAuthorityCode('GEOGCS')
        except:
            pass
        
        return {
            'is_geographic': is_geographic,
            'is_projected': srs.IsProjected(),
            'proj_name': proj_name,
            'unit_name': unit_name,
            'unit_value': unit_value,
            'epsg_code': epsg_code,
            'wkt': proj_wkt
        }
    except Exception as e:
        return None


def get_cgcs2000_3deg_cm_epsg(center_longitude):
    """根据中心经度计算 CGCS2000 3 度带中央子午线与对应 EPSG。"""
    import math
    central_meridian = int(math.floor(center_longitude / 3.0 + 0.5) * 3)
    central_meridian = max(
        CGCS2000_3DEG_CM_MIN_LONGITUDE,
        min(CGCS2000_3DEG_CM_MAX_LONGITUDE, central_meridian),
    )
    epsg = CGCS2000_3DEG_CM_EPSG_START + (central_meridian - CGCS2000_3DEG_CM_MIN_LONGITUDE) // 3
    return epsg, central_meridian


def reproject_raster_to_cgcs2000(input_path, source_srs, center_x, center_y, temp_dir=None):
    """
    读取数据后将影像重投影到 CGCS2000 3 度带并降采样到 EXTRACT_TARGET_RES_M 米/像素，
    用于面积计算与模型推理（模型按 3 米分辨率训练）。
    - 地理坐标系：gdal.Warp 到 CGCS2000 3 度带，同时 -tr 3 3（投影后单位为米）
    - 已是投影坐标系：若像素大小与目标分辨率偏差超过 10%，同坐标系重采样 VRT 到 3 米；
      否则原样使用（返回 None, None）
    落盘为 VRT 文件（几 KB 的 XML，引用原始栅格），返回 (vrt_path, target_srs)；
    重投影/重采样失败时返回 (None, None)。VRT 文件写入 temp_dir（由调用方负责清理）。
    """
    try:
        coord_info = analyze_coordinate_system(source_srs.ExportToWkt())
        if coord_info is None:
            return None, None

        vrt_dir = temp_dir if (temp_dir and os.path.isdir(temp_dir)) else os.path.dirname(input_path)
        base_name = os.path.splitext(os.path.basename(input_path))[0]

        if coord_info['is_projected']:
            # 已投影：仅在像素分辨率与目标不一致时做同坐标系重采样
            ds_tmp = gdal.Open(input_path)
            if ds_tmp is None:
                return None, None
            px = abs(ds_tmp.GetGeoTransform()[1])
            ds_tmp = None
            if abs(px - EXTRACT_TARGET_RES_M) <= 0.1 * EXTRACT_TARGET_RES_M:
                return None, None
            vrt_path = os.path.join(vrt_dir, f"{base_name}_res{EXTRACT_TARGET_RES_M:g}m.vrt")
            warped = gdal.Warp(vrt_path, input_path, dstSRS=source_srs, format="VRT",
                               xRes=EXTRACT_TARGET_RES_M, yRes=EXTRACT_TARGET_RES_M,
                               resampleAlg="bilinear")
            if warped is None:
                return None, None
            warped = None
            print(f"  降采样: {px:.4f} 米/像素 → {EXTRACT_TARGET_RES_M:g} 米/像素 (同坐标系)")
            return vrt_path, source_srs

        # 地理坐标系：转 WGS84 经纬度算 CGCS2000 带号
        source_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        wgs84_srs = osr.SpatialReference()
        wgs84_srs.ImportFromEPSG(4326)
        wgs84_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        try:
            transform = osr.CoordinateTransformation(source_srs, wgs84_srs)
            center_lon, center_lat, _ = transform.TransformPoint(center_x, center_y, 0)
        except Exception:
            # 退回：直接把地理坐标当作经纬度
            center_lon, center_lat = center_x, center_y

        target_epsg, central_meridian = get_cgcs2000_3deg_cm_epsg(center_lon)
        target_srs = osr.SpatialReference()
        target_srs.ImportFromEPSG(target_epsg)

        # 落盘 VRT（轻量 XML，引用原始栅格做重投影+降采样）；streaming 函数可像普通文件一样 gdal.Open 它
        vrt_path = os.path.join(vrt_dir, f"{base_name}_cgcs2000.vrt")
        warped = gdal.Warp(vrt_path, input_path, dstSRS=target_srs, format="VRT",
                           xRes=EXTRACT_TARGET_RES_M, yRes=EXTRACT_TARGET_RES_M,
                           resampleAlg="bilinear")
        if warped is None:
            return None, None
        warped = None  # 释放 dataset 句柄，让 VRT 文件可被后续 gdal.Open 复用
        print(f"  重投影+降采样: CGCS2000 / 3-degree Gauss-Kruger CM {central_meridian}E "
              f"(EPSG:{target_epsg}), {EXTRACT_TARGET_RES_M:g} 米/像素")
        return vrt_path, target_srs
    except Exception as e:
        logger.warning(f"重投影到 CGCS2000 失败，将使用原始坐标系: {e}")
        return None, None


def calculate_projected_area(geom, source_srs, center_lon, center_lat):
    """
    Calculate area in square meters and mu.
    """
    try:
        coord_info = analyze_coordinate_system(source_srs.ExportToWkt())
        if coord_info is None:
            return 0.0, 0.0

        # Convert geographic coordinates to projected coordinates when needed.
        if coord_info['is_geographic'] and ENABLE_COORDINATE_PROJECTION:
            # Try several projection methods.
            projection_methods = []
            
            # Method 1: UTM.
            utm_zone = int((center_lon + 180) / 6) + 1
            if center_lat >= 0:
                utm_srs = osr.SpatialReference()
                utm_srs.ImportFromEPSG(32600 + utm_zone)  # northern hemisphere UTM
                projection_methods.append(('UTM', utm_srs))
            else:
                utm_srs = osr.SpatialReference()
                utm_srs.ImportFromEPSG(32700 + utm_zone)  # southern hemisphere UTM
                projection_methods.append(('UTM', utm_srs))
            
            # Method 2: Albers equal-area projection.
            try:
                albers_srs = osr.SpatialReference()
                albers_srs.SetProjCS("Albers Equal Area Conic")
                albers_srs.SetWellKnownGeogCS("WGS84")
                albers_srs.SetACEA(
                    center_lat - 5, center_lat + 5,
                    center_lat, center_lon,
                    0, 1
                )
                projection_methods.append(('Albers', albers_srs))
            except Exception as e:
                pass
            
            # Method 3: Web Mercator.
            web_mercator_srs = osr.SpatialReference()
            web_mercator_srs.ImportFromEPSG(3857)
            projection_methods.append(('Web Mercator', web_mercator_srs))
            
            # Method 4: simple equirectangular projection.
            equirectangular_srs = osr.SpatialReference()
            equirectangular_srs.SetProjCS("Equirectangular")
            equirectangular_srs.SetWellKnownGeogCS("WGS84")
            equirectangular_srs.SetEquirectangular(center_lat, center_lon, 0, 0)
            projection_methods.append(('Equirectangular', equirectangular_srs))

            # Try each projection method.
            for method_name, target_srs in projection_methods:
                try:
                    # Try direct transformation.
                    transform = osr.CoordinateTransformation(source_srs, target_srs)
                    projected_geom = None
                    
                    if transform is not None:
                        projected_geom = geom.Clone()
                        result = projected_geom.Transform(transform)
                        if result != 0:
                            projected_geom = None
                    
                    # Fall back to WGS84 as an intermediate CRS.
                    if projected_geom is None:
                        try:
                            wgs84_srs = osr.SpatialReference()
                            wgs84_srs.ImportFromEPSG(4326)
                            
                            # Transform to WGS84 first.
                            transform_to_wgs84 = osr.CoordinateTransformation(source_srs, wgs84_srs)
                            if transform_to_wgs84 is None:
                                continue
                            
                            wgs84_geom = geom.Clone()
                            result1 = wgs84_geom.Transform(transform_to_wgs84)
                            if result1 != 0:
                                continue
                            
                            # Then transform from WGS84 to the target CRS.
                            transform_to_target = osr.CoordinateTransformation(wgs84_srs, target_srs)
                            if transform_to_target is None:
                                continue
                            
                            result2 = wgs84_geom.Transform(transform_to_target)
                            if result2 != 0:
                                continue
                            
                            projected_geom = wgs84_geom
                            
                        except Exception as e:
                            continue
                    
                    if projected_geom is None:
                        continue

                    if projected_geom.IsValid():
                        area_sqm = projected_geom.GetArea()
                        area_mu = area_sqm / 666.67
                        if area_sqm > 0:
                            return area_sqm, area_mu
                except Exception as e:
                    continue
            
            # If all projections fail, use a simple approximate planar calculation.
            try:
                # Convert degree differences to meters approximately.
                import math
                
                # Get geometry envelope.
                envelope = geom.GetEnvelope()
                min_x, max_x, min_y, max_y = envelope
                
                # Calculate lon/lat differences.
                lon_diff = max_x - min_x
                lat_diff = max_y - min_y
                
                # Approximate meters per degree.
                lat_rad = math.radians(center_lat)
                meters_per_degree_lat = 111320.0
                meters_per_degree_lon = 111320.0 * math.cos(lat_rad)
                
                # Calculate area in square meters.
                area_sqm = lon_diff * lat_diff * meters_per_degree_lat * meters_per_degree_lon
                area_mu = area_sqm / 666.67
                
                if area_sqm > 0:
                    return area_sqm, area_mu
                else:
                    return 0.0, 0.0
            except Exception as e:
                return 0.0, 0.0
        else:
            # Already projected.
            area_sqm = geom.GetArea()
            area_mu = area_sqm / 666.67
            return area_sqm, area_mu

    except Exception as e:
        return 0.0, 0.0

def extract_location_info(filename):
    """
    Extract location text and numeric code from filename.
    """
    import re
    
    try:
        # Extract Chinese characters as location.
        chinese_pattern = r'[\u4e00-\u9fff]+'
        chinese_matches = re.findall(chinese_pattern, filename)
        location = chinese_matches[0] if chinese_matches else "unknown"
        
        # Extract digits as code.
        number_pattern = r'\d+'
        number_matches = re.findall(number_pattern, filename)
        postcode = number_matches[0] if number_matches else "000000"
        
        # Normalize returned strings.
        location = str(location).strip() if location else "unknown"
        postcode = str(postcode).strip() if postcode else "000000"
        
        return location, postcode
    except Exception as e:
        logger.warning(f"extract location info failed: {e}, using default values")
        return "unknown", "000000"


def check_and_fix_tiff(file_path):
    gdal.ErrorReset()
    dataset = gdal.Open(file_path)
    if dataset is None:
        raise IOError(f"cannot open file: {file_path}")

    error_msg = gdal.GetLastErrorMsg()
    del dataset

    if "Invalid data type for tag StripByteCounts" in error_msg:
        dir_name, file_name = os.path.split(file_path)
        base_name, ext = os.path.splitext(file_name)
        fixed_file = os.path.join(dir_name, f"{base_name}_fixed{ext}")

        cmd = [
            "gdal_translate",
            "-of", "GTiff",
            "-co", "COMPRESS=LZW", "-co", "TILED=YES", "-co", "BIGTIFF=YES",
            file_path,
            fixed_file
        ]
        try:
            result = subprocess.run(
                cmd,
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True
            )
            return fixed_file
        except subprocess.CalledProcessError as e:
            raise RuntimeError(f"cannot repair TIFF file: {file_path}")
    else:
        return file_path


def image_normalization(img, img_min=0, img_max=255, epsilon=1e-12):
    img = np.float32(img)
    img = (img - np.min(img)) * (img_max - img_min) / \
          ((np.max(img) - np.min(img)) + epsilon) + img_min
    return img


def postprocess_model_output(res, h, w, threshold=0.8):
    res = F.interpolate(res, size=(h, w), mode='bilinear', align_corners=False)
    res = res.sigmoid().data.cpu().numpy().squeeze()
    res = (res - res.min()) / (res.max() - res.min() + 1e-8)
    return (res > threshold).astype(np.uint8) * 255


def get_model_device(model, gpu_id=0):
    try:
        return next(model.parameters()).device
    except Exception:
        return torch.device(f"cuda:{gpu_id}") if torch.cuda.is_available() else torch.device("cpu")


def input_and_output(pic_path, model, cfg, loader=None, generate_data=True, scale_size=None, gpu_id=0, temp_dir=TEMP_DIR):
    image_size = cfg.crop_size

    im_proj, im_geotrans, im_width, im_height, im_data = read_img(pic_path)
    
    if len(im_data.shape) == 3:
        if im_data.shape[0] >= 3:
            arr = [im_data[idx] for idx in range(3)]
        else:
            arr = [im_data[idx] if idx < im_data.shape[0] else im_data[-1] for idx in range(3)]
    else:
        arr = [im_data, im_data, im_data]
    
    data = np.dstack(arr)

    raw_h, raw_w = data.shape[:2]

    b = cfg.padding_size
    row = raw_h // image_size + 1
    col = raw_w // image_size + 1
    radius_h = row * image_size - raw_h
    radius_w = col * image_size - raw_w
    data = cv2.copyMakeBorder(data, 0, radius_h, 0, radius_w, cv2.BORDER_REFLECT)

    data = cv2.copyMakeBorder(data, b, b, b, b, cv2.BORDER_REFLECT)

    h, w = data.shape[:2]

    data = np.array(data)
    mask_whole = np.zeros((row * image_size, col * image_size), dtype=np.uint8)

    if generate_data == False:
        result = []
        with torch.no_grad():
            for batch in loader:
                img_file_name, inputs = batch
                h, w = inputs.shape[2:]
                temp = 0
                net = model
                net.eval()
                model_device = get_model_device(net, gpu_id)
                img = inputs.to(model_device)
                _, _, res, e = net(img)
                res = postprocess_model_output(res, h, w, threshold=0.8)
                indices = res
                temp += indices

                preds = temp / 1
                preds = cv2.resize(preds, (h, w))
                result.append(preds)
        map_list = [str(i.name) for i in Path(temp_dir).iterdir() if i.is_file()]
    for i in range(row):
        for j in range(col):
            if generate_data:
                crop_img = redundancy_crop(data, i, j, image_size, cfg)
                ch, cw, _ = crop_img.shape
                io.imsave(f'{temp_dir}/{i}_{j}.png', crop_img.astype(np.uint8))
            else:
                temp = result[map_list.index(f'{i}_{j}.png')]
                temp = redundancy_crop2(temp, cfg)
                mask_whole[i * image_size:i * image_size + image_size,
                j * image_size:j * image_size + image_size] = temp
    return mask_whole[:raw_h, :raw_w]


def redundancy_crop(img, i, j, targetSize, cfg):
    if len(img.shape) > 2:
        temp_img = img[i * targetSize:i * targetSize + targetSize + 2 * cfg.padding_size,
                   j * targetSize:j * targetSize + targetSize + 2 * cfg.padding_size, :]
    else:
        temp_img = img[i * targetSize:i * targetSize + targetSize + 2 * cfg.padding_size,
                   j * targetSize:j * targetSize + targetSize + 2 * cfg.padding_size]
    return temp_img


def redundancy_crop2(img, cfg):
    h = img.shape[0]
    w = img.shape[1]
    temp_img = img[cfg.padding_size:h - cfg.padding_size, cfg.padding_size:w - cfg.padding_size]
    return temp_img


class DatasetImageMaskContourDist(Dataset):
    def __init__(self, dir):
        self.file_names = os.listdir(dir)
        self.dir = dir

    def __len__(self):
        return len(self.file_names)

    def __getitem__(self, idx):
        img_file_name = self.file_names[idx]
        image = load_image(os.path.join(self.dir, img_file_name))
        return img_file_name, image


def load_image(path):
    img = Image.open(path)
    data_transforms = transforms.Compose([
        transforms.ToTensor(),
        transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225]),
    ])
    img = data_transforms(img)
    return img


def get_dataset_loaders(temp_dir=TEMP_DIR):
    batch_size = 1
    test_dataset = DatasetImageMaskContourDist(temp_dir)
    test_loader = DataLoader(test_dataset, batch_size=batch_size, num_workers=0)
    return test_loader


def mkdir(path):
    if not os.path.exists(path):
        os.mkdir(path)


def smooth_contour_chaikin(coords, iterations=3, weight=0.75):
    smoothed = coords[:]
    for _ in range(iterations):
        new_coords = []
        for i in range(len(smoothed) - 1):
            p1 = smoothed[i]
            p2 = smoothed[i + 1]
            q1 = (weight * p1[0] + (1 - weight) * p2[0], weight * p1[1] + (1 - weight) * p2[1])
            q2 = ((1 - weight) * p1[0] + weight * p2[0], (1 - weight) * p1[1] + weight * p2[1])
            new_coords.extend([q1, q2])
        if len(new_coords) > 0:
            new_coords.append(new_coords[0])
        smoothed = new_coords
    return smoothed


def point_to_line_distance(point, line_start, line_end):
    """Calculate distance from a point to a line segment."""
    try:
        x0, y0 = point
        x1, y1 = line_start
        x2, y2 = line_end
        
        # Squared segment length.
        line_length_sq = (x2 - x1) ** 2 + (y2 - y1) ** 2
        
        if line_length_sq == 0:
            # If the segment has zero length, return distance to the start point.
            return ((x0 - x1) ** 2 + (y0 - y1) ** 2) ** 0.5
        
        # Calculate point-to-segment distance.
        t = max(0, min(1, ((x0 - x1) * (x2 - x1) + (y0 - y1) * (y2 - y1)) / line_length_sq))
        projection_x = x1 + t * (x2 - x1)
        projection_y = y1 + t * (y2 - y1)
        
        return ((x0 - projection_x) ** 2 + (y0 - projection_y) ** 2) ** 0.5
    except:
        return 0


def douglas_peucker_recursive(points, tolerance):
    """Douglas-Peucker simplification."""
    if len(points) <= 2:
        return points
    
    # Find the point farthest from the baseline.
    max_distance = 0
    max_index = 0
    
    for i in range(1, len(points) - 1):
        distance = point_to_line_distance(points[i], points[0], points[-1])
        if distance > max_distance:
            max_distance = distance
            max_index = i
    
    # Recurse when max distance exceeds tolerance.
    if max_distance > tolerance:
        # Process both segments recursively.
        left_points = douglas_peucker_recursive(points[:max_index + 1], tolerance)
        right_points = douglas_peucker_recursive(points[max_index:], tolerance)
        
        # Merge and avoid duplicated point.
        return left_points[:-1] + right_points
    else:
        # Keep endpoints when max distance is within tolerance.
        return [points[0], points[-1]]


def apply_douglas_peucker_simplification(coords, tolerance=0.000003):
    """Apply Douglas-Peucker simplification."""
    try:
        if len(coords) <= 3:
            return coords
        
        # Ensure ring closure.
        if coords[0] != coords[-1]:
            coords = coords + [coords[0]]
        
        # Apply Douglas-Peucker.
        simplified = douglas_peucker_recursive(coords, tolerance)
        
        # Ensure enough points remain.
        if len(simplified) < 3:
            return coords
        
        # Ensure output ring closure.
        if simplified[0] != simplified[-1]:
            simplified.append(simplified[0])
        
        return simplified
    except Exception as e:
        return coords








def smooth_contour(coords, method="chaikin", iterations=3, douglas_peucker_tolerance=0.000003, **kwargs):
    """Smooth and simplify contour coordinates."""
    # Smooth first.
    if method.lower() == "chaikin":
        smoothed_coords = smooth_contour_chaikin(coords, iterations)
    else:
        smoothed_coords = smooth_contour_chaikin(coords, iterations)
    
    # Then simplify with Douglas-Peucker.
    if douglas_peucker_tolerance > 0:
        simplified_coords = apply_douglas_peucker_simplification(smoothed_coords, douglas_peucker_tolerance)
        return simplified_coords
    else:
        return smoothed_coords


def read_img(filename):
    dataset = gdal.Open(filename)
    im_width = dataset.RasterXSize
    im_height = dataset.RasterYSize
    im_geotrans = dataset.GetGeoTransform()
    im_proj = dataset.GetProjection()
    im_data = dataset.ReadAsArray(0, 0, im_width, im_height)
    del dataset
    return im_proj, im_geotrans, im_width, im_height, im_data


def read_img_metadata(filename):
    dataset = gdal.Open(filename)
    im_width = dataset.RasterXSize
    im_height = dataset.RasterYSize
    im_geotrans = dataset.GetGeoTransform()
    im_proj = dataset.GetProjection()
    im_bands = dataset.RasterCount
    del dataset
    return im_proj, im_geotrans, im_width, im_height, im_bands


def read_img_patch(filename, x_offset, y_offset, x_size, y_size):
    dataset = gdal.Open(filename)
    patch_data = dataset.ReadAsArray(x_offset, y_offset, x_size, y_size)
    del dataset
    return patch_data


def write_img(filename, im_proj, im_geotrans, im_data):
    if len(im_data.shape) == 3:
        im_bands, im_height, im_width = im_data.shape
    else:
        im_height, im_width = im_data.shape
        im_bands = 1

    driver = gdal.GetDriverByName("GTiff")
    dataset = driver.Create(filename, im_width, im_height, im_bands, gdal.GDT_Byte,
                            options=["COMPRESS=LZW", "TILED=YES", "BIGTIFF=YES"])
    dataset.SetGeoTransform(im_geotrans)
    dataset.SetProjection(im_proj)

    if im_bands == 1:
        dataset.GetRasterBand(1).WriteArray(im_data)
    else:
        for i in range(im_bands):
            dataset.GetRasterBand(i + 1).WriteArray(im_data[i])

    del dataset


def preprocess_nodata_image(pic_path, output_dir=None):
    """Detect and fix NoData white-edge regions on the input image."""
    base_name = os.path.basename(pic_path)
    name_without_ext, ext = os.path.splitext(base_name)
    if output_dir is None:
        output_dir = os.path.dirname(pic_path)
    output_path = os.path.join(output_dir, f"{name_without_ext}_nodata_fixed{ext}")

    if os.path.exists(output_path):
        print(f"  使用已处理的图像: {os.path.basename(output_path)}")
        return output_path

    im_proj, im_geotrans, im_width, im_height, im_data = read_img(pic_path)

    if len(im_data.shape) == 3:
        if im_data.shape[0] >= 3:
            arr = [im_data[idx] for idx in range(3)]
        else:
            arr = [im_data[idx] if idx < im_data.shape[0] else im_data[-1] for idx in range(3)]
    else:
        arr = [im_data, im_data, im_data]

    data = np.dstack(arr)

    white_mask = np.all(data == 255, axis=2).astype(np.uint8)
    if not np.any(white_mask):
        print(f"  未检测到NoData白边，使用原图")
        return pic_path

    border_mask = np.zeros_like(white_mask)
    border_mask[0, :] = 1
    border_mask[-1, :] = 1
    border_mask[:, 0] = 1
    border_mask[:, -1] = 1
    seed_mask = white_mask & border_mask

    if not np.any(seed_mask):
        print(f"  白色区域不在边缘，使用原图")
        return pic_path

    labeled, _ = ndimage.label(white_mask)
    border_labels = set(labeled[seed_mask > 0])
    border_labels.discard(0)
    edge_white_mask = np.isin(labeled, list(border_labels))

    nodata_ratio = np.sum(edge_white_mask) / (im_width * im_height) * 100
    print(f"  检测到NoData白边，占比: {nodata_ratio:.2f}%")

    data[edge_white_mask] = [0, 0, 0]

    if len(im_data.shape) == 3:
        processed_data = np.zeros_like(im_data)
        for i in range(min(3, im_data.shape[0])):
            processed_data[i] = data[:, :, i]
        if im_data.shape[0] > 3:
            for i in range(3, im_data.shape[0]):
                processed_data[i] = im_data[i]
    else:
        processed_data = data[:, :, 0]

    write_img(output_path, im_proj, im_geotrans, processed_data)
    print(f"  已保存处理后的图像: {os.path.basename(output_path)}")

    return output_path


def split_image_in_half(input_path, output_dir=None, split_direction='horizontal'):
    """Split a large image into two halves using gdal_translate."""
    if output_dir is None:
        output_dir = os.path.dirname(input_path)

    base_name = os.path.basename(input_path)
    name_without_ext, ext = os.path.splitext(base_name)

    im_proj, im_geotrans, im_width, im_height, im_bands = read_img_metadata(input_path)

    print(f"  图像尺寸: {im_width}x{im_height}, 波段数: {im_bands}")
    print(f"  切分方向: {'水平（上下）' if split_direction == 'horizontal' else '垂直（左右）'}")

    if split_direction == 'horizontal':
        half1_height = im_height // 2
        half2_height = im_height - half1_height

        half1_path = os.path.join(output_dir, f"{name_without_ext}_half1{ext}")
        half2_path = os.path.join(output_dir, f"{name_without_ext}_half2{ext}")

        print(f"  创建切分图像1: {os.path.basename(half1_path)} (0-{half1_height})")
        expected_size = im_width * half1_height * im_bands * 1.1
        expected_size_mb = expected_size / 1024 / 1024
        print(f"    数据量: {im_width * half1_height * im_bands / 1024 / 1024 / 1024:.2f} GB (未压缩)")
        start_time = time.time()
        cmd1 = [
            'gdal_translate', '-of', 'GTiff',
            '-srcwin', '0', '0', str(im_width), str(half1_height),
            '-co', 'COMPRESS=LZW', '-co', 'BIGTIFF=YES', '-co', 'TILED=YES',
            input_path, half1_path
        ]
        try:
            process1 = subprocess.Popen(cmd1, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        text=True, bufsize=1, universal_newlines=True)
            last_print_time = start_time
            while True:
                output = process1.stdout.readline()
                if output == '' and process1.poll() is not None:
                    break
                current_time = time.time()
                if current_time - last_print_time >= 10:
                    elapsed = current_time - start_time
                    if os.path.exists(half1_path):
                        current_size = os.path.getsize(half1_path)
                        current_size_mb = current_size / 1024 / 1024
                        progress = min(100, (current_size / expected_size) * 100)
                        print(f"    进度: {progress:.1f}% | 已写入: {current_size_mb:.1f} MB / {expected_size_mb:.1f} MB | 耗时: {elapsed / 60:.1f} 分钟")
                    else:
                        print(f"    正在初始化... 已耗时: {elapsed / 60:.1f} 分钟")
                    last_print_time = current_time
            process1.wait()
            if process1.returncode != 0:
                raise subprocess.CalledProcessError(process1.returncode, cmd1)
            elapsed1 = time.time() - start_time
            final_size = os.path.getsize(half1_path) / 1024 / 1024 if os.path.exists(half1_path) else 0
            print(f"    OK 切分图像1完成，耗时: {elapsed1 / 60:.2f} 分钟 ({elapsed1:.2f} 秒)，文件大小: {final_size:.1f} MB")
        except subprocess.CalledProcessError as e:
            raise IOError(f"无法切分图像1: {str(e)}")

        print(f"  创建切分图像2: {os.path.basename(half2_path)} ({half1_height}-{im_height})")
        expected_size2 = im_width * half2_height * im_bands * 1.1
        expected_size_mb2 = expected_size2 / 1024 / 1024
        print(f"    数据量: {im_width * half2_height * im_bands / 1024 / 1024 / 1024:.2f} GB (未压缩)")
        start_time = time.time()
        cmd2 = [
            'gdal_translate', '-of', 'GTiff',
            '-srcwin', '0', str(half1_height), str(im_width), str(half2_height),
            '-co', 'COMPRESS=LZW', '-co', 'BIGTIFF=YES', '-co', 'TILED=YES',
            input_path, half2_path
        ]
        try:
            process2 = subprocess.Popen(cmd2, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        text=True, bufsize=1, universal_newlines=True)
            last_print_time = start_time
            while True:
                output = process2.stdout.readline()
                if output == '' and process2.poll() is not None:
                    break
                current_time = time.time()
                if current_time - last_print_time >= 10:
                    elapsed = current_time - start_time
                    if os.path.exists(half2_path):
                        current_size = os.path.getsize(half2_path)
                        current_size_mb = current_size / 1024 / 1024
                        progress = min(100, (current_size / expected_size2) * 100)
                        print(f"    进度: {progress:.1f}% | 已写入: {current_size_mb:.1f} MB / {expected_size_mb2:.1f} MB | 耗时: {elapsed / 60:.1f} 分钟")
                    else:
                        print(f"    正在初始化... 已耗时: {elapsed / 60:.1f} 分钟")
                    last_print_time = current_time
            process2.wait()
            if process2.returncode != 0:
                raise subprocess.CalledProcessError(process2.returncode, cmd2)
            elapsed2 = time.time() - start_time
            final_size2 = os.path.getsize(half2_path) / 1024 / 1024 if os.path.exists(half2_path) else 0
            print(f"    OK 切分图像2完成，耗时: {elapsed2 / 60:.2f} 分钟 ({elapsed2:.2f} 秒)，文件大小: {final_size2:.1f} MB")
        except subprocess.CalledProcessError as e:
            raise IOError(f"无法切分图像2: {str(e)}")

    else:
        # Vertical split
        half1_width = im_width // 2
        half2_width = im_width - half1_width

        half1_path = os.path.join(output_dir, f"{name_without_ext}_half1{ext}")
        half2_path = os.path.join(output_dir, f"{name_without_ext}_half2{ext}")

        print(f"  创建切分图像1: {os.path.basename(half1_path)} (0-{half1_width})")
        expected_size = half1_width * im_height * im_bands * 1.1
        expected_size_mb = expected_size / 1024 / 1024
        print(f"    数据量: {half1_width * im_height * im_bands / 1024 / 1024 / 1024:.2f} GB (未压缩)")
        start_time = time.time()
        cmd1 = [
            'gdal_translate', '-of', 'GTiff',
            '-srcwin', '0', '0', str(half1_width), str(im_height),
            '-co', 'COMPRESS=LZW', '-co', 'BIGTIFF=YES', '-co', 'TILED=YES',
            input_path, half1_path
        ]
        try:
            process1 = subprocess.Popen(cmd1, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        text=True, bufsize=1, universal_newlines=True)
            last_print_time = start_time
            while True:
                output = process1.stdout.readline()
                if output == '' and process1.poll() is not None:
                    break
                current_time = time.time()
                if current_time - last_print_time >= 10:
                    elapsed = current_time - start_time
                    if os.path.exists(half1_path):
                        current_size = os.path.getsize(half1_path)
                        current_size_mb = current_size / 1024 / 1024
                        progress = min(100, (current_size / expected_size) * 100)
                        print(f"    进度: {progress:.1f}% | 已写入: {current_size_mb:.1f} MB / {expected_size_mb:.1f} MB | 耗时: {elapsed / 60:.1f} 分钟")
                    else:
                        print(f"    正在初始化... 已耗时: {elapsed / 60:.1f} 分钟")
                    last_print_time = current_time
            process1.wait()
            if process1.returncode != 0:
                raise subprocess.CalledProcessError(process1.returncode, cmd1)
            elapsed1 = time.time() - start_time
            final_size = os.path.getsize(half1_path) / 1024 / 1024 if os.path.exists(half1_path) else 0
            print(f"    OK 切分图像1完成，耗时: {elapsed1 / 60:.2f} 分钟 ({elapsed1:.2f} 秒)，文件大小: {final_size:.1f} MB")
        except subprocess.CalledProcessError as e:
            raise IOError(f"无法切分图像1: {str(e)}")

        print(f"  创建切分图像2: {os.path.basename(half2_path)} ({half1_width}-{im_width})")
        expected_size2 = half2_width * im_height * im_bands * 1.1
        expected_size_mb2 = expected_size2 / 1024 / 1024
        print(f"    数据量: {half2_width * im_height * im_bands / 1024 / 1024 / 1024:.2f} GB (未压缩)")
        start_time = time.time()
        cmd2 = [
            'gdal_translate', '-of', 'GTiff',
            '-srcwin', str(half1_width), '0', str(half2_width), str(im_height),
            '-co', 'COMPRESS=LZW', '-co', 'BIGTIFF=YES', '-co', 'TILED=YES',
            input_path, half2_path
        ]
        try:
            process2 = subprocess.Popen(cmd2, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        text=True, bufsize=1, universal_newlines=True)
            last_print_time = start_time
            while True:
                output = process2.stdout.readline()
                if output == '' and process2.poll() is not None:
                    break
                current_time = time.time()
                if current_time - last_print_time >= 10:
                    elapsed = current_time - start_time
                    if os.path.exists(half2_path):
                        current_size = os.path.getsize(half2_path)
                        current_size_mb = current_size / 1024 / 1024
                        progress = min(100, (current_size / expected_size2) * 100)
                        print(f"    进度: {progress:.1f}% | 已写入: {current_size_mb:.1f} MB / {expected_size_mb2:.1f} MB | 耗时: {elapsed / 60:.1f} 分钟")
                    else:
                        print(f"    正在初始化... 已耗时: {elapsed / 60:.1f} 分钟")
                    last_print_time = current_time
            process2.wait()
            if process2.returncode != 0:
                raise subprocess.CalledProcessError(process2.returncode, cmd2)
            elapsed2 = time.time() - start_time
            final_size2 = os.path.getsize(half2_path) / 1024 / 1024 if os.path.exists(half2_path) else 0
            print(f"    OK 切分图像2完成，耗时: {elapsed2 / 60:.2f} 分钟 ({elapsed2:.2f} 秒)，文件大小: {final_size2:.1f} MB")
        except subprocess.CalledProcessError as e:
            raise IOError(f"无法切分图像2: {str(e)}")

    print(f"  图像切分完成")
    return half1_path, half2_path


def input_and_output_streaming(pic_path, model, cfg, loader=None, generate_data=True, scale_size=None, gpu_id=0,
                               temp_dir=TEMP_DIR):
    """Streaming tile processing: read image patches on demand to reduce memory."""
    image_size = cfg.crop_size
    padding = cfg.padding_size

    im_proj, im_geotrans, im_width, im_height, im_bands = read_img_metadata(pic_path)

    raw_h, raw_w = im_height, im_width
    row = raw_h // image_size + 1
    col = raw_w // image_size + 1

    mask_whole = np.zeros((row * image_size, col * image_size), dtype=np.uint8)

    if generate_data == False:
        result = []
        with torch.no_grad():
            for batch in loader:
                img_file_name, inputs = batch
                h, w = inputs.shape[2:]
                temp = 0
                net = model
                net.eval()
                model_device = get_model_device(net, gpu_id)
                img = inputs.to(model_device)
                _, _, res, e = net(img)
                res = postprocess_model_output(res, h, w, threshold=0.8)
                indices = res
                temp += indices
                preds = temp / 1
                preds = cv2.resize(preds, (h, w))
                result.append(preds)
        map_list = [str(i.name) for i in Path(temp_dir).iterdir() if i.is_file()]

    slice_start_time = time.time()
    for i in range(row):
        for j in range(col):
            if generate_data:
                ideal_y_start = i * image_size - padding
                ideal_x_start = j * image_size - padding
                ideal_y_end = i * image_size + image_size + padding
                ideal_x_end = j * image_size + image_size + padding

                actual_y_start = max(0, ideal_y_start)
                actual_x_start = max(0, ideal_x_start)
                actual_y_end = min(im_height, ideal_y_end)
                actual_x_end = min(im_width, ideal_x_end)

                pad_top = actual_y_start - ideal_y_start
                pad_left = actual_x_start - ideal_x_start
                pad_bottom = ideal_y_end - actual_y_end
                pad_right = ideal_x_end - actual_x_end

                x_size = actual_x_end - actual_x_start
                y_size = actual_y_end - actual_y_start
                patch_data = read_img_patch(pic_path, actual_x_start, actual_y_start, x_size, y_size)

                if len(patch_data.shape) == 3:
                    if patch_data.shape[0] >= 3:
                        arr = [patch_data[idx] for idx in range(3)]
                    else:
                        arr = [patch_data[idx] if idx < patch_data.shape[0] else patch_data[-1] for idx in range(3)]
                else:
                    arr = [patch_data, patch_data, patch_data]

                crop_img = np.dstack(arr)

                if pad_top > 0 or pad_bottom > 0 or pad_left > 0 or pad_right > 0:
                    crop_img = cv2.copyMakeBorder(crop_img, pad_top, pad_bottom, pad_left, pad_right,
                                                  cv2.BORDER_REFLECT)

                target_h = image_size + 2 * padding
                target_w = image_size + 2 * padding
                crop_img = crop_img[:target_h, :target_w]

                # Edge NoData white replacement using ndimage
                white_mask = np.all(crop_img == 255, axis=2).astype(np.uint8)
                if np.any(white_mask):
                    border_mask = np.zeros_like(white_mask)
                    border_mask[0, :] = 1
                    border_mask[-1, :] = 1
                    border_mask[:, 0] = 1
                    border_mask[:, -1] = 1
                    seed_mask = white_mask & border_mask
                    if np.any(seed_mask):
                        labeled, _ = ndimage.label(white_mask)
                        border_labels = set(labeled[seed_mask > 0])
                        border_labels.discard(0)
                        edge_white_mask = np.isin(labeled, list(border_labels))
                        crop_img[edge_white_mask] = [0, 0, 0]

                io.imsave(f'{temp_dir}/{i}_{j}.png', crop_img.astype(np.uint8))
            else:
                temp = result[map_list.index(f'{i}_{j}.png')]
                temp = redundancy_crop2(temp, cfg)
                mask_whole[i * image_size:i * image_size + image_size,
                j * image_size:j * image_size + image_size] = temp

    return mask_whole[:raw_h, :raw_w]


def replace_edge_white_with_black(crop_img):
    white_mask = np.all(crop_img == 255, axis=2).astype(np.uint8)
    if not np.any(white_mask):
        return crop_img

    border_mask = np.zeros_like(white_mask)
    border_mask[0, :] = 1
    border_mask[-1, :] = 1
    border_mask[:, 0] = 1
    border_mask[:, -1] = 1
    seed_mask = white_mask & border_mask
    if not np.any(seed_mask):
        return crop_img

    _, labels = cv2.connectedComponents(white_mask, connectivity=8)
    border_labels = np.unique(labels[seed_mask > 0])
    border_labels = border_labels[border_labels != 0]
    if border_labels.size:
        crop_img[np.isin(labels, border_labels)] = [0, 0, 0]
    return crop_img


def direct_inference_streaming(pic_path, model, cfg, gpu_id=0):
    image_size = cfg.crop_size
    padding = cfg.padding_size

    im_proj, im_geotrans, im_width, im_height, im_bands = read_img_metadata(pic_path)
    raw_h, raw_w = im_height, im_width
    row = raw_h // image_size + 1
    col = raw_w // image_size + 1
    mask_whole = np.zeros((row * image_size, col * image_size), dtype=np.uint8)

    model_device = get_model_device(model, gpu_id)
    model.eval()
    data_transforms = transforms.Compose([
        transforms.ToTensor(),
        transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225]),
    ])

    processed_blocks = 0
    with torch.no_grad():
        for i in range(row):
            for j in range(col):
                ideal_y_start = i * image_size - padding
                ideal_x_start = j * image_size - padding
                ideal_y_end = i * image_size + image_size + padding
                ideal_x_end = j * image_size + image_size + padding

                actual_y_start = max(0, ideal_y_start)
                actual_x_start = max(0, ideal_x_start)
                actual_y_end = min(im_height, ideal_y_end)
                actual_x_end = min(im_width, ideal_x_end)

                pad_top = actual_y_start - ideal_y_start
                pad_left = actual_x_start - ideal_x_start
                pad_bottom = ideal_y_end - actual_y_end
                pad_right = ideal_x_end - actual_x_end

                x_size = actual_x_end - actual_x_start
                y_size = actual_y_end - actual_y_start
                patch_data = read_img_patch(pic_path, actual_x_start, actual_y_start, x_size, y_size)

                if len(patch_data.shape) == 3:
                    if patch_data.shape[0] >= 3:
                        arr = [patch_data[idx] for idx in range(3)]
                    else:
                        arr = [patch_data[idx] if idx < patch_data.shape[0] else patch_data[-1] for idx in range(3)]
                else:
                    arr = [patch_data, patch_data, patch_data]

                crop_img = np.dstack(arr)
                if pad_top > 0 or pad_bottom > 0 or pad_left > 0 or pad_right > 0:
                    crop_img = cv2.copyMakeBorder(
                        crop_img, pad_top, pad_bottom, pad_left, pad_right, cv2.BORDER_REFLECT
                    )

                target_h = image_size + 2 * padding
                target_w = image_size + 2 * padding
                crop_img = crop_img[:target_h, :target_w]
                # Edge NoData white replacement using ndimage (matching predict0318)
                white_mask = np.all(crop_img == 255, axis=2).astype(np.uint8)
                if np.any(white_mask):
                    border_mask = np.zeros_like(white_mask)
                    border_mask[0, :] = 1
                    border_mask[-1, :] = 1
                    border_mask[:, 0] = 1
                    border_mask[:, -1] = 1
                    seed_mask = white_mask & border_mask
                    if np.any(seed_mask):
                        labeled, _ = ndimage.label(white_mask)
                        border_labels = set(labeled[seed_mask > 0])
                        border_labels.discard(0)
                        edge_white_mask = np.isin(labeled, list(border_labels))
                        crop_img[edge_white_mask] = [0, 0, 0]

                pil_img = Image.fromarray(crop_img.astype(np.uint8))
                tensor_img = data_transforms(pil_img).unsqueeze(0).to(model_device)
                _, _, res, _ = model(tensor_img)
                h, w = tensor_img.shape[2:]
                res = postprocess_model_output(res, h, w, threshold=0.8)
                res_cropped = res[padding:padding + image_size, padding:padding + image_size]

                mask_whole[i * image_size:i * image_size + image_size,
                           j * image_size:j * image_size + image_size] = res_cropped

                processed_blocks += 1
                if processed_blocks % 20 == 0:
                    print(f"    processed {processed_blocks}/{row * col} blocks")

    return mask_whole[:raw_h, :raw_w]


def predict_with_model(model, cfg, current_img_path, save_path, model_name="model1", temp_dir=TEMP_DIR, reuse_temp=False):
    start_time = time.time()
    print(f"开始处理文件: {os.path.basename(current_img_path)}")

    if torch.cuda.is_available():
        model = model.cuda(0)

    # NoData preprocessing (non-streaming mode only, to avoid full-image memory load)
    if not USE_STREAMING:
        preprocess_start = time.time()
        processed_img_path = preprocess_nodata_image(current_img_path, output_dir=os.path.dirname(current_img_path))
        if processed_img_path != current_img_path:
            print(f"  NoData预处理耗时: {time.time() - preprocess_start:.2f} 秒")
            current_img_path = processed_img_path

    img_read_start = time.time()
    if USE_STREAMING:
        im_proj, im_geotrans, im_width, im_height, im_bands = read_img_metadata(current_img_path)
        print(f"  图像元数据读取耗时: {time.time() - img_read_start:.2f} 秒 (流式模式)")
    else:
        im_proj, im_geotrans, im_width, im_height, im_data = read_img(current_img_path)
        print(f"  图像读取耗时: {time.time() - img_read_start:.2f} 秒")

    # 读取数据后重投影到 CGCS2000 3 度带，用于面积（亩）计算与 shapefile 输出
    # 重投影产出轻量 VRT 文件（引用原始栅格），后续推理/几何/面积均基于该 VRT
    center_x_src = im_geotrans[0] + im_width * im_geotrans[1] / 2
    center_y_src = im_geotrans[3] + im_height * im_geotrans[5] / 2
    source_srs_tmp = osr.SpatialReference(wkt=im_proj)
    vrt_path, _ = reproject_raster_to_cgcs2000(
        current_img_path, source_srs_tmp, center_x_src, center_y_src, temp_dir=temp_dir
    )
    if vrt_path is not None:
        # 用重投影后的元数据覆盖本地变量，后续几何/面积/shapefile 坐标系自动跟随
        im_proj, im_geotrans, im_width, im_height, im_bands = read_img_metadata(vrt_path)
        inference_input = vrt_path
    else:
        inference_input = current_img_path

    center_x = im_geotrans[0] + im_width * im_geotrans[1] / 2
    center_y = im_geotrans[3] + im_height * im_geotrans[5] / 2
    source_srs = osr.SpatialReference(wkt=im_proj)

    filename = os.path.split(current_img_path)[-1]
    name = filename.split(".")[0].replace("_fixed", "")
    try:
        if isinstance(name, str):
            name = name.encode('utf-8', errors='ignore').decode('utf-8')
    except Exception as e:
        logger.warning(f"filename utf-8 normalize failed: {e}")

    inference_start_time = time.time()
    if USE_STREAMING and USE_DIRECT_INFERENCE:
        mask_result = direct_inference_streaming(inference_input, model, cfg, gpu_id=0)
    elif USE_STREAMING:
        if not reuse_temp:
            if not os.path.exists(temp_dir):
                os.makedirs(temp_dir)
            input_and_output_streaming(inference_input, model, cfg, generate_data=True, gpu_id=0, temp_dir=temp_dir)
        test_loader = get_dataset_loaders(temp_dir)
        mask_result = input_and_output_streaming(inference_input, model, cfg, loader=test_loader,
                                                 generate_data=False, scale_size=1, gpu_id=0, temp_dir=temp_dir)
    else:
        if not reuse_temp:
            if not os.path.exists(temp_dir):
                os.makedirs(temp_dir)
            input_and_output(inference_input, model, cfg,
                             generate_data=True, gpu_id=0, temp_dir=temp_dir)
        test_loader = get_dataset_loaders(temp_dir)
        mask_result = input_and_output(inference_input, model, cfg, loader=test_loader,
                                       generate_data=False, scale_size=1, gpu_id=0, temp_dir=temp_dir)
    mask_result = mask_result.astype(np.uint8)
    inference_time = time.time() - inference_start_time
    print(f"  模型推理耗时: {inference_time:.2f} 秒")

    if SHOW_POSTPROCESS_PROGRESS:
        print("  开始后处理...")

    postprocess_start_time = time.time()
    total_pixels = mask_result.shape[0] * mask_result.shape[1]
    if total_pixels > MAX_PIXELS_FOR_SMALL_OBJECT_REMOVAL:
        postprocess_data = mask_result
        if postprocess_data.max() <= 1:
            postprocess_data = (postprocess_data * 255).astype(np.uint8)
    else:
        try:
            postprocess_data = remove_small_objects(mask_result > 0, min_size=800).astype(np.uint8)
            postprocess_data = (postprocess_data * 255).astype(np.uint8)
        except MemoryError:
            postprocess_data = mask_result
            if postprocess_data.max() <= 1:
                postprocess_data = (postprocess_data * 255).astype(np.uint8)

    contours, hierarchy = cv2.findContours(
        postprocess_data, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    a, b, c = im_geotrans[1], im_geotrans[2], im_geotrans[0]
    d, e, f = im_geotrans[4], im_geotrans[5], im_geotrans[3]
    polygons = []
    for contour in contours:
        if len(contour) < 3 or cv2.contourArea(contour) <= MIN_AREA_THRESHOLD:
            continue

        points = contour.reshape(-1, 2).astype(np.float64)
        x_geo = c + a * points[:, 0] + b * points[:, 1]
        y_geo = f + d * points[:, 0] + e * points[:, 1]
        geo_coords = list(zip(x_geo.tolist(), y_geo.tolist()))
        if len(geo_coords) >= 3:
            if geo_coords[0] != geo_coords[-1]:
                geo_coords.append(geo_coords[0])
            polygons.append(geo_coords)

    postprocess_time = time.time() - postprocess_start_time
    print(f"image '{name}' postprocess time: {postprocess_time:.2f}s")

    strVectorFile = os.path.join(save_path, f"{name}_{model_name}.shp")
    ogr.RegisterAll()
    oDriver = ogr.GetDriverByName("ESRI Shapefile")
    if oDriver is None:
        return None

    srs = osr.SpatialReference(wkt=im_proj)
    oDS, oLayer = _create_shapefile_layer(oDriver, strVectorFile, "TestPolygon", srs)
    if oLayer is None:
        return None

    oFieldID = ogr.FieldDefn("OBJECTID", ogr.OFTInteger)
    oLayer.CreateField(oFieldID, 1)

    oFieldDLMC = ogr.FieldDefn("DLMC", ogr.OFTString)
    oFieldDLMC.SetWidth(50)
    oLayer.CreateField(oFieldDLMC, 1)

    oFieldLocation = ogr.FieldDefn("xiangzhen", ogr.OFTString)
    oFieldLocation.SetWidth(100)
    oLayer.CreateField(oFieldLocation, 1)

    oFieldPostcode = ogr.FieldDefn("code", ogr.OFTString)
    oFieldPostcode.SetWidth(20)
    oLayer.CreateField(oFieldPostcode, 1)

    oFieldMJ = ogr.FieldDefn("mj", ogr.OFTReal)
    oLayer.CreateField(oFieldMJ, 1)

    oFieldMU = ogr.FieldDefn("mu", ogr.OFTReal)
    oLayer.CreateField(oFieldMU, 1)

    oDefn = oLayer.GetLayerDefn()
    feature_count = 0
    location, postcode = extract_location_info(filename)

    oLayer.StartTransaction()
    for coords in polygons:
        ring = ogr.Geometry(ogr.wkbLinearRing)
        for x, y in coords:
            ring.AddPoint(x, y)

        polygon = ogr.Geometry(ogr.wkbPolygon)
        polygon.AddGeometry(ring)

        try:
            area_sqm, area_mu = calculate_projected_area(
                polygon, source_srs, center_x, center_y
            )
            if area_mu < 0.1 or area_mu > MAX_AREA_MU:
                continue
        except Exception:
            continue

        feature_count += 1
        oFeature = ogr.Feature(oDefn)
        oFeature.SetField("OBJECTID", feature_count)
        oFeature.SetField("DLMC", FIELD_TYPE)
        oFeature.SetField("xiangzhen", location)
        oFeature.SetField("code", postcode)
        oFeature.SetField("mj", area_sqm)
        oFeature.SetField("mu", area_mu)
        oFeature.SetGeometry(polygon)
        oLayer.CreateFeature(oFeature)
        oFeature = None

    oLayer.CommitTransaction()
    _finalize_shapefile(oDS, strVectorFile)
    return strVectorFile


def check_and_fix_topology(shapefile_path):
    """Check and fix topology issues in a SHP file (overlapping polygons + self-intersections)."""
    try:
        import geopandas as gpd
        from shapely.validation import explain_validity
        gdf = gpd.read_file(shapefile_path, encoding='utf-8')
        if len(gdf) == 0:
            return 0
        print(f"  开始拓扑检查: {os.path.basename(shapefile_path)} (共 {len(gdf)} 个要素)")
        use_spatial_index = rtree_index is not None
        if use_spatial_index:
            idx = rtree_index.Index()
            for i, geom in enumerate(gdf.geometry):
                if geom is not None and not geom.is_empty:
                    idx.insert(i, geom.bounds)
        else:
            print("    rtree 不可用，改用穷举扫描（会更慢）")
        overlapping_pairs = []
        processed_pairs = set()
        for i, geom1 in enumerate(gdf.geometry):
            if geom1 is None or geom1.is_empty:
                continue
            candidates = list(idx.intersection(geom1.bounds)) if use_spatial_index else range(len(gdf))
            for j in candidates:
                if i >= j or (i, j) in processed_pairs:
                    continue
                geom2 = gdf.geometry.iloc[j]
                if geom2 is None or geom2.is_empty:
                    continue
                try:
                    if geom1.intersects(geom2):
                        intersection = geom1.intersection(geom2)
                        if not intersection.is_empty and intersection.area > 0:
                            overlapping_pairs.append((i, j))
                            processed_pairs.add((i, j))
                except Exception:
                    continue
        if len(overlapping_pairs) > 0:
            print(f"    发现 {len(overlapping_pairs)} 对重叠要素，开始修复...")
            to_remove = set()
            for i, j in overlapping_pairs:
                if i in to_remove or j in to_remove:
                    continue
                geom1 = gdf.geometry.iloc[i]
                geom2 = gdf.geometry.iloc[j]
                if geom1 is None or geom2 is None:
                    continue
                if geom1.area > geom2.area:
                    to_remove.add(j)
                elif geom2.area > geom1.area:
                    to_remove.add(i)
                else:
                    to_remove.add(j)
            if len(to_remove) > 0:
                gdf = gdf.drop(gdf.index[list(to_remove)])
                gdf = gdf.reset_index(drop=True)
                print(f"    已删除 {len(to_remove)} 个较小的重叠要素")
        else:
            print(f"    OK 未发现重叠要素")
        fixed_invalid = 0
        for idx_val in gdf.index:
            geom = gdf.geometry.iloc[idx_val]
            if geom is not None and not geom.is_valid:
                reason = explain_validity(geom)
                if "Self-intersection" in reason:
                    print(f"    WARNING 要素 {idx_val} 存在自相交: {reason}")
                try:
                    fixed_geom = geom.buffer(0)
                    if fixed_geom is not None and not fixed_geom.is_empty and fixed_geom.is_valid:
                        gdf.at[idx_val, 'geometry'] = fixed_geom
                        fixed_invalid += 1
                except Exception:
                    pass
        if fixed_invalid > 0:
            print(f"    已修复 {fixed_invalid} 个无效几何体（含自相交）")
        gdf.to_file(shapefile_path, encoding='utf-8')
        print(f"    OK 拓扑检查完成，共处理 {len(overlapping_pairs)} 对重叠，修复 {fixed_invalid} 个无效面")
        return len(overlapping_pairs)
    except Exception as e:
        print(f"    拓扑检查失败: {str(e)}")
        return 0


def check_topology_all_shp_files(output_folder):
    """Check and fix topology for all SHP files in the output folder."""
    from pathlib import Path
    try:
        shp_files = list(Path(output_folder).glob('*.shp'))
        shp_files = [f for f in shp_files if not f.name.endswith('_原始.shp')]
        if not shp_files:
            print("  未找到 SHP 文件")
            return
        print(f"\n开始 SHP 拓扑检查...")
        print(f"  找到 {len(shp_files)} 个 SHP 文件")
        total_fixed = 0
        for shp_file in shp_files:
            total_fixed += check_and_fix_topology(str(shp_file))
        print(f"  拓扑检查完成，共修复 {total_fixed} 对重叠要素")
    except Exception as e:
        print(f"  SHP 拓扑检查失败: {str(e)}")


def simplify_all_shp_files(output_folder, simplification_tolerance=None, target_meters=0.35):
    """Simplify all SHP files using GeoPandas, with auto CRS detection."""
    import geopandas as gpd
    from pathlib import Path
    try:
        shp_files = list(Path(output_folder).glob('*.shp'))
        if not shp_files:
            print("  未找到 SHP 文件")
            return
        print(f"  找到 {len(shp_files)} 个 SHP 文件，开始简化...")
        for shp_file in shp_files:
            try:
                gdf = gpd.read_file(str(shp_file), encoding='utf-8')
                if simplification_tolerance is None:
                    crs = gdf.crs
                    if crs is None:
                        tolerance = target_meters
                        unit = "米（假设）"
                    elif crs.is_geographic:
                        tolerance = target_meters / 111320.0
                        unit = f"度（约{target_meters}米）"
                    else:
                        tolerance = target_meters
                        unit = "米"
                    print(f"    {shp_file.name}: 容差={tolerance} {unit}")
                else:
                    tolerance = simplification_tolerance
                original = sum(len(list(geom.exterior.coords)) for geom in gdf.geometry if hasattr(geom, 'exterior'))
                gdf['geometry'] = gdf['geometry'].simplify(tolerance, preserve_topology=True)
                simplified = sum(len(list(geom.exterior.coords)) for geom in gdf.geometry if hasattr(geom, 'exterior'))
                gdf.to_file(str(shp_file), encoding='utf-8')
                rate = (1 - simplified / original) * 100 if original > 0 else 0
                print(f"    {shp_file.name}: {original} -> {simplified} 点 (压缩 {rate:.1f}%)")
            except Exception as e:
                print(f"    {shp_file.name}: 简化失败 - {str(e)}")
        print("  SHP 文件简化完成")
    except Exception as e:
        print(f"  SHP 后处理失败: {str(e)}")


def smooth_all_shp_files(output_folder, iterations=1, weight=0.96):
    """Apply Chaikin smoothing to all SHP files in the output folder."""
    import geopandas as gpd
    from pathlib import Path
    try:
        shp_files = list(Path(output_folder).glob('*.shp'))
        if not shp_files:
            print("  未找到 SHP 文件")
            return
        print(f"  找到 {len(shp_files)} 个 SHP 文件，开始 Chaikin 平滑...")
        for shp_file in shp_files:
            try:
                gdf = gpd.read_file(str(shp_file), encoding='utf-8')
                original = sum(len(list(geom.exterior.coords)) for geom in gdf.geometry if hasattr(geom, 'exterior'))
                smoothed_geometries = []
                for geom in gdf.geometry:
                    if hasattr(geom, 'exterior'):
                        coords = list(geom.exterior.coords)
                        sc = smooth_contour_chaikin(coords, iterations, weight)
                        smoothed_geometries.append(Polygon(sc) if len(sc) >= 3 else geom)
                    else:
                        smoothed_geometries.append(geom)
                gdf['geometry'] = smoothed_geometries
                after = sum(len(list(geom.exterior.coords)) for geom in gdf.geometry if hasattr(geom, 'exterior'))
                gdf.to_file(str(shp_file), encoding='utf-8')
                print(f"    {shp_file.name}: {original} -> {after} 点 (Chaikin 平滑)")
            except Exception as e:
                print(f"    {shp_file.name}: 平滑失败 - {str(e)}")
        print("  SHP 文件 Chaikin 平滑完成")
    except Exception as e:
        print(f"  SHP Chaikin 平滑失败: {str(e)}")


def predict_seg_dry_land_model(cfg):
    global MODEL_DRY_LAND_PATH

    start_time = time.time()
    save_path = cfg.save_path
    if os.path.exists(save_path):
        rmtree(save_path)
    mkdir(save_path)

    imgList = []
    for file_name in os.listdir(cfg.data_path):
        file_path = os.path.join(cfg.data_path, file_name)
        if file_name.lower().endswith(('.tif', '.tiff')):
            if FIX_TIFF:
                fixed_path = check_and_fix_tiff(file_path)
                imgList.append(fixed_path)
            else:
                imgList.append(file_path)
    num = len(imgList)

    # MODEL_PATH override (compatible with predict0318 platform integration)
    model_weight_path = MODEL_PATH if MODEL_PATH else MODEL_DRY_LAND_PATH
    if model_weight_path is None:
        _setup()
        model_weight_path = MODEL_DRY_LAND_PATH

    if not model_weight_path or not os.path.exists(model_weight_path):
        print(f"错误：找不到模型文件: {model_weight_path}")
        return False

    print(f"模型路径: {model_weight_path}")
    model = _load_model(model_weight_path)
    model.eval()
    if torch.cuda.is_available():
        model = model.cuda(0)

    total_processing_time = 0
    successful_images = 0
    for i in range(num):
        img_process_start = time.time()
        print(f"\nprocessing image {i+1}/{num}: {os.path.basename(imgList[i])}")
        current_img_path = imgList[i]

        # 每图独立临时目录: 旧共享 TEMP_DIR 在源码树内且先 rmtree 再建,
        # 两个提取任务并发时会互删切片; mkdtemp 隔离后用完即清
        tmp_base = getattr(config, "tmp_path", None) or None
        shared_temp_dir = tempfile.mkdtemp(prefix="aqmi_predict_", dir=tmp_base)

        try:
            result_path = predict_with_model(
                model, cfg, current_img_path, save_path, "model1", shared_temp_dir, reuse_temp=False
            )
            if result_path and os.path.exists(result_path):
                successful_images += 1
        except Exception as e:
            print(f"  dry-land model failed: {str(e)}")

        try:
            if os.path.exists(shared_temp_dir):
                shutil.rmtree(shared_temp_dir)
        except Exception as e:
            print(f"  temp dir cleanup failed: {str(e)}")

        if torch.cuda.is_available():
            torch.cuda.empty_cache()

        img_process_time = time.time() - img_process_start
        total_processing_time += img_process_time
        print(f"image {i+1} finished, time: {img_process_time:.2f}s")

    total_time = time.time() - start_time
    print(f"\ninference finished, total time: {total_time:.2f}s")
    print(f"image processing total time: {total_processing_time:.2f}s")
    if num > 0:
        print(f"average image processing time: {total_processing_time/num:.2f}s")
    return successful_images > 0


def process(input_folder, output_folder):
    global MODEL_DRY_LAND_PATH

    overall_start_time = time.time()
    if not os.path.exists(input_folder):
        return False

    if not os.path.isdir(input_folder):
        return False

    if os.path.abspath(input_folder) == os.path.abspath(output_folder):
        logger.error("input_folder and output_folder must be different")
        return False

    supported_files = []
    for ext in SUPPORTED_EXTENSIONS:
        supported_files.extend(list(Path(input_folder).glob(f"*{ext}")))
        supported_files.extend(
            list(Path(input_folder).glob(f"*{ext.upper()}")))

    if not supported_files:
        return False

    try:
        os.makedirs(output_folder, exist_ok=True)
    except Exception as e:
        return False
    
    model_path = MODEL_PATH if MODEL_PATH else MODEL_DRY_LAND_PATH
    if model_path is None:
        _setup()
        model_path = MODEL_DRY_LAND_PATH

    if not model_path or not os.path.exists(model_path):
        logger.error(f"dry-land model file does not exist: {model_path}")
        return False


    # 局部配置对象(仅承载 data/save 路径与切片尺寸); 命名避开模块级 aqmi.config.Config
    class RunConfig:
        def __init__(self):
            self.data_path = input_folder
            self.save_path = output_folder
            self.crop_size = CROP_SIZE
            self.padding_size = PADDING_SIZE

    cfg = RunConfig()

    try:
        if not predict_seg_dry_land_model(cfg):
            return False

        # Post-processing pipeline (matching predict0318)
        check_topology_all_shp_files(output_folder)
        print("\n开始 SHP 后处理（GeoPandas 简化）...")
        simplify_all_shp_files(output_folder, simplification_tolerance=None, target_meters=0.35)
        if SMOOTH_ENABLED:
            print("\n开始 SHP 后处理（Chaikin 平滑）...")
            smooth_all_shp_files(output_folder, iterations=CHAIKIN_ITERATIONS, weight=0.96)

        overall_time = time.time() - overall_start_time
        print(f"\n=================== 处理完成 ===================")
        print(f"整个流程完成，总耗时: {overall_time:.2f} 秒")
        return True
    except Exception as e:
        overall_time = time.time() - overall_start_time
        logger.error(f"process failed, total time: {overall_time:.2f}s, error: {e}")
        return False


if __name__ == '__main__':
    pass
