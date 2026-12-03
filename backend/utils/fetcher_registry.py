"""出版商与抓取器的唯一登记表；读取管理信息时不加载浏览器驱动。"""

from importlib import import_module


FETCHER_REGISTRY = {
    "Springer Nature": ("Nat_fetcher", "NatureFetcher"),
    "Cell Press": ("Cell_fetcher", "CellFetcher"),
    "Elsevier": ("Elsevier_fetcher", "ElsevierFetcher"),
    "Science": ("AAAS_fetcher", "ScienceFetcher"),
    "AAAS": ("AAAS_fetcher", "ScienceFetcher"),
    "American Chemical Society": ("ACS_fetcher", "ACSFetcher"),
    "Royal Society of Chemistry": ("RSC_fetcher", "RSCFetcher"),
    "Wiley": ("Wiely_fetcher", "WileyFetcher"),
    "Taylor & Francis": ("Taylor_fetcher", "TaylorFetcher"),
    "MDPI": ("MDPI_fetcher", "MDPIFetcher"),
    "Frontiers": ("Frontiers_fetcher", "FrontiersFetcher"),
}


def load_fetcher_map() -> dict:
    result = {}
    for publisher, definition in FETCHER_REGISTRY.items():
        module_name, class_name = definition
        module = import_module("utils.fetcher." + module_name)
        result[publisher] = getattr(module, class_name)
    return result
