from dataclasses import dataclass
from typing import List, Optional
import geopandas as gpd
import glob
import os

import matplotlib
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
matplotlib.use('Agg')
os.environ['MPLBACKEND'] = 'Agg'

from aqmi import constant


font_path = os.path.join(constant.AQMI_DIR, 'fonts',
                         'SourceHanSansSC-Bold.otf')

zhfont = matplotlib.font_manager.FontProperties(fname=font_path)


@dataclass
class ShpAttribute:
    file_path: str
    columns: List[str]
    shape: tuple
    crs: Optional[str]
    bounds: Optional[List[float]]
    geometry_type: List[str]
    data: Optional[List[dict]]


def read_shp(shp_dir: str) -> List[ShpAttribute]:
    """
    read specify dir shp file and convert to ShpAttribute list

    Return:
    List[ShpAttribute]
    """

    if not os.path.exists(shp_dir):
        raise FileNotFoundError(f'{shp_dir} non-existence')

    try:
        shp_pattern = os.path.join(shp_dir, "**", "*.shp")
        shp_files = glob.glob(shp_pattern, recursive=True)

        shp_attributes = []
        for shp_file in shp_files:
            gdf = gpd.read_file(shp_file)

            shp_attr = ShpAttribute(
                file_path=shp_file,
                columns=list(gdf.columns),
                shape=gdf.shape,
                crs=str(gdf.crs) if gdf.crs else None,
                bounds=gdf.total_bounds.tolist() if not gdf.empty else None,
                geometry_type=gdf.geom_type.unique().tolist() if not gdf.empty else [],
                data=gdf.to_dict('records') if not gdf.empty else []
            )
            shp_attributes.append(shp_attr)

    except Exception as e:
        raise e

    return shp_attributes


def _add_north_arrow(ax, minx: float, miny: float, maxx: float, maxy: float):
    """
    Add north arrow to the map

    Args:
        ax: Matplotlib axis object
        minx, miny, maxx, maxy: Map bounds
    """
    # North arrow position (upper left)
    arrow_x = minx + (maxx - minx) * 0.08
    arrow_y = miny + (maxy - miny) * 0.92
    arrow_length = (maxy - miny) * 0.06

    # Draw north arrow
    ax.annotate('', xy=(arrow_x, arrow_y), xytext=(arrow_x, arrow_y - arrow_length),
                arrowprops=dict(arrowstyle='->', lw=3, color='black'))
    ax.text(arrow_x, arrow_y + arrow_length * 0.3, 'N',
            horizontalalignment='center', verticalalignment='center',
            fontsize=12, fontweight='bold', color='black',
            bbox=dict(boxstyle="circle,pad=0.2", facecolor='white', edgecolor='black'))


def _add_scale_bar(ax, minx: float, miny: float, maxx: float, maxy: float):
    """
    Add scale bar to the map

    Args:
        ax: Matplotlib axis object
        minx, miny, maxx, maxy: Map bounds
    """
    # Scale bar
    map_width = maxx - minx
    scale_length = map_width * 0.2  # Scale bar is 20% of map width
    scale_x_start = minx + (maxx - minx) * 0.05
    scale_y = miny + (maxy - miny) * 0.08

    # Draw scale bar line
    ax.plot([scale_x_start, scale_x_start + scale_length],
            [scale_y, scale_y], 'k-', linewidth=4)

    # Draw scale bar ticks
    tick_height = (maxy - miny) * 0.01
    ax.plot([scale_x_start, scale_x_start],
            [scale_y - tick_height, scale_y + tick_height], 'k-', linewidth=2)
    ax.plot([scale_x_start + scale_length, scale_x_start + scale_length],
            [scale_y - tick_height, scale_y + tick_height], 'k-', linewidth=2)

    # Add scale label (approximate conversion for degrees to km)
    scale_km = round(scale_length * 111)  # 1 degree ≈ 111 km
    ax.text(scale_x_start + scale_length/2, scale_y + tick_height * 3,
            f'{scale_km} km', horizontalalignment='center',
            fontsize=10, fontweight='bold',
            bbox=dict(boxstyle="round,pad=0.2", facecolor='white', edgecolor='black'))


def _add_coordinate_grid(ax):
    """
    Add coordinate grid to the map

    Args:
        ax: Matplotlib axis object
    """
    ax.grid(True, alpha=0.3, linestyle='--', linewidth=0.5, color='gray')


def _add_coordinate_labels(ax, minx: float, miny: float, maxx: float, maxy: float):
    """
    Add coordinate labels to map corners

    Args:
        ax: Matplotlib axis object
        minx, miny, maxx, maxy: Map bounds
    """
    ax.text(0.02, 0.02, f'({minx:.3f}, {miny:.3f})', transform=ax.transAxes,
            fontsize=8, bbox=dict(boxstyle="round,pad=0.2", facecolor='white', alpha=0.7))
    ax.text(0.98, 0.98, f'({maxx:.3f}, {maxy:.3f})', transform=ax.transAxes,
            fontsize=8, ha='right', va='top',
            bbox=dict(boxstyle="round,pad=0.2", facecolor='white', alpha=0.7))


def _add_metadata_info(ax, dry_count: int, paddy_count: int, crs_info: str):
    """
    Add metadata information box to the map

    Args:
        ax: Matplotlib axis object
        dry_count: Number of dry field plots
        paddy_count: Number of paddy field plots
        crs_info: Coordinate reference system information
    """
    total_plots = dry_count + paddy_count
    metadata_text = f"Total: {total_plots} plots\nCRS: {crs_info}"
    ax.text(0.02, 0.98, metadata_text, transform=ax.transAxes,
            fontsize=9, verticalalignment='top',
            bbox=dict(boxstyle="round,pad=0.3", facecolor='white',
                      edgecolor='gray', alpha=0.9))


def _create_legend_with_stats(dry_count: int, paddy_count: int):
    """
    Create legend elements with statistics

    Args:
        dry_count: Number of dry field plots
        paddy_count: Number of paddy field plots

    Returns:
        List of legend elements
    """

    legend_elements = [
        mpatches.Rectangle((0, 0), 1, 1, facecolor='#B8D62F',
                           edgecolor='black', label=f'旱田 ({dry_count})'),
        mpatches.Rectangle((0, 0), 1, 1, facecolor="#4A90E2",
                           edgecolor='black', label=f'水田 ({paddy_count})')
    ]
    return legend_elements


def _apply_map_styling(fig, ax):
    """
    Apply standard map styling

    Args:
        fig: Matplotlib figure object
        ax: Matplotlib axis object
    """
    # Set background color to light blue
    fig.patch.set_facecolor('#E6F3FF')
    ax.set_facecolor('#E6F3FF')

    # Remove axis but keep ticks for grid
    ax.set_xticks([])
    ax.set_yticks([])

    # Adjust figure margins
    plt.subplots_adjust(left=0.05, right=0.95, top=0.92, bottom=0.08)

    # Add border frame
    for spine in ax.spines.values():
        spine.set_visible(True)
        spine.set_linewidth(2)
        spine.set_color('black')


def generate_farmland_image(dry_field: ShpAttribute, paddy_field: ShpAttribute,
                            output_path: str = None, title: str = "Farmland Classification") -> str:
    """
    Generate farmland classification JPEG image from two ShpAttribute objects

    Args:
        dry_field: ShpAttribute object for dry farmland
        paddy_field: ShpAttribute object for paddy field
        output_path: Output file path for the JPEG image
        title: Title for the generated image

    Returns:
        str: Path to the generated JPEG file
    """
    
    # 关闭交互模式
    plt.ioff()
    
    # 清理之前可能存在的图形
    plt.close('all')
    
    fig = None
    ax = None
    
    try:
        # 输入参数验证
        if dry_field is None and paddy_field is None:
            raise ValueError("Both dry_field and paddy_field cannot be None")
            
        # Create GeoDataFrames from ShpAttribute data with error handling
        dry_gdf = gpd.GeoDataFrame()
        paddy_gdf = gpd.GeoDataFrame()
        
        if dry_field is not None and dry_field.data:
            try:
                dry_gdf = gpd.GeoDataFrame(dry_field.data)
            except Exception as e:
                print(f"Warning: Failed to create dry_field GeoDataFrame: {e}")
                
        if paddy_field is not None and paddy_field.data:
            try:
                paddy_gdf = gpd.GeoDataFrame(paddy_field.data)
            except Exception as e:
                print(f"Warning: Failed to create paddy_field GeoDataFrame: {e}")

        # Set output path if not provided
        if output_path is None:
            if dry_field and hasattr(dry_field, 'file_path') and dry_field.file_path:
                base_dir = os.path.dirname(dry_field.file_path)
            elif paddy_field and hasattr(paddy_field, 'file_path') and paddy_field.file_path:
                base_dir = os.path.dirname(paddy_field.file_path)
            else:
                base_dir = os.getcwd()
            output_path = os.path.join(base_dir, "farmland_classification.jpeg")

        # 确保输出目录存在
        output_dir = os.path.dirname(output_path)
        os.makedirs(output_dir, exist_ok=True)

        # Create figure with specified style
        fig, ax = plt.subplots(figsize=(12, 10))

        # Apply standard map styling
        _apply_map_styling(fig, ax)

        # Get combined bounds for map elements positioning
        all_bounds = []
        if not dry_gdf.empty and 'geometry' in dry_gdf.columns:
            all_bounds.extend(dry_gdf.total_bounds)
        if not paddy_gdf.empty and 'geometry' in paddy_gdf.columns:
            all_bounds.extend(paddy_gdf.total_bounds)

        # Plot dry farmland in yellow-green color
        if not dry_gdf.empty and 'geometry' in dry_gdf.columns:
            dry_gdf.plot(ax=ax, color='#B8D62F', alpha=0.8,
                        edgecolor='black', linewidth=0.3)

        # Plot paddy field in blue color
        if not paddy_gdf.empty and 'geometry' in paddy_gdf.columns:
            paddy_gdf.plot(ax=ax, color='#4A90E2', alpha=0.8,
                          edgecolor='black', linewidth=0.3)

        # Add map elements if bounds are available
        if all_bounds:
            minx, miny = min(all_bounds[0::4]), min(all_bounds[1::4])
            maxx, maxy = max(all_bounds[2::4]), max(all_bounds[3::4])

            # Add north arrow
            _add_north_arrow(ax, minx, miny, maxx, maxy)

        # Set title with black bold font
        ax.set_title(title, fontsize=18, fontweight='bold',
                    color='black', pad=20, fontproperties=zhfont)

        # Calculate statistics
        dry_count = len(dry_gdf) if not dry_gdf.empty else 0
        paddy_count = len(paddy_gdf) if not paddy_gdf.empty else 0
        
        # 安全获取 crs 信息
        crs_info = "Unknown CRS"
        if dry_field and hasattr(dry_field, 'crs') and dry_field.crs:
            crs_info = dry_field.crs
        elif paddy_field and hasattr(paddy_field, 'crs') and paddy_field.crs:
            crs_info = paddy_field.crs

        # Create and position legend with statistics
        legend_elements = _create_legend_with_stats(dry_count, paddy_count)

        ax.legend(handles=legend_elements, loc='lower right',
                  bbox_to_anchor=(0.98, 0.02), fontsize=14,
                  frameon=True, fancybox=True, shadow=True,
                  facecolor='white', edgecolor='black', prop=zhfont)

        # Save as JPEG with high quality
        plt.savefig(output_path, format='jpeg', dpi=300, bbox_inches='tight',
                    facecolor='#E6F3FF', edgecolor='black', pad_inches=0.2)

        return output_path
        
    except Exception as e:
        # 记录错误但不重新抛出，确保清理能执行
        print(f"Error in generate_farmland_image: {e}")
        raise
        
    finally:
        # 确保资源清理
        try:
            if fig is not None:
                plt.close(fig)
            # 清理所有图形
            plt.close('all')
            
            # 强制垃圾回收
            import gc
            gc.collect()
            
        except Exception as cleanup_error:
            print(f"Warning: Error during cleanup: {cleanup_error}")