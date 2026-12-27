"""
clustering/product_cluster.py — Grammage-aware product clustering.

Groups unmatched product names for manual mapping in the Exception Editor.

Design decisions:
  - Uses TF-IDF char n-grams (NOT semantic embeddings) because products
    differ by numbers (225g vs 450g) which embeddings would ignore.
  - After initial TF-IDF clustering, performs a MANDATORY grammage split:
    any cluster where members have different grammage values is split into
    sub-clusters, one per unique grammage.
  - This guarantees that "champ nugget 225g" and "champ nugget 450g"
    are NEVER in the same cluster, regardless of text similarity.
"""

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.cluster import AgglomerativeClustering

from normalization import extract_grammage, extract_pieces


# ---------------------------------------------------------------------------
# CONSTANTS
# ---------------------------------------------------------------------------
# TF-IDF cosine distance threshold. 0.1 means >= 0.9 similarity.
CLUSTER_DISTANCE_THRESHOLD = 0.1
# Maximum products to cluster (AgglomerativeClustering is O(N^2) memory)
MAX_CLUSTER_SIZE = 1000


def _split_cluster_by_grammage(members: list) -> dict:
    """Split a cluster into sub-clusters based on grammage + piece count.
    
    Returns dict of { (grammage, pieces): [member_strings] }.
    Products with no grammage info go into a (None, None) bucket.
    """
    buckets = {}
    for member in members:
        g = extract_grammage(member)
        p = extract_pieces(member)
        key = (g, p)
        buckets.setdefault(key, []).append(member)
    return buckets


def cluster_unmatched_products(unique_products: list) -> dict:
    """Cluster unmatched product strings with grammage-safe splitting.
    
    Returns { cluster_id: [list of strings in cluster] }
    
    Algorithm:
      1. TF-IDF char n-gram vectorization
      2. Agglomerative clustering (cosine distance, strict threshold)
      3. Post-cluster grammage split: any cluster with mixed grammage
         is split into separate sub-clusters
    
    This guarantees products with different weights (225g vs 450g) or
    different piece counts (22pc vs 12pc) are NEVER grouped together.
    """
    if not unique_products:
        return {}
    if len(unique_products) == 1:
        return {0: unique_products}

    # Cap to prevent memory explosion
    if len(unique_products) > MAX_CLUSTER_SIZE:
        unique_products = unique_products[:MAX_CLUSTER_SIZE]

    try:
        # Step 1: TF-IDF vectorization
        vectorizer = TfidfVectorizer(analyzer='char_wb', ngram_range=(2, 4))
        X = vectorizer.fit_transform(unique_products)
        embeddings = X.toarray()

        # Step 2: Agglomerative clustering
        clustering_model = AgglomerativeClustering(
            n_clusters=None,
            metric='cosine',
            linkage='average',
            distance_threshold=CLUSTER_DISTANCE_THRESHOLD,
        )
        clustering_model.fit(embeddings)

        raw_clusters = {}
        for idx, cluster_id in enumerate(clustering_model.labels_):
            if cluster_id not in raw_clusters:
                raw_clusters[cluster_id] = []
            raw_clusters[cluster_id].append(unique_products[idx])

        # Step 3: Grammage-safe split
        final_clusters = {}
        next_id = 0
        for _cid, members in raw_clusters.items():
            grammage_buckets = _split_cluster_by_grammage(members)
            for _gkey, bucket_members in grammage_buckets.items():
                final_clusters[next_id] = bucket_members
                next_id += 1

        return final_clusters

    except Exception as e:
        print(f"Error during clustering: {e}")
        # Fallback to 1 cluster per item
        return {i: [p] for i, p in enumerate(unique_products)}
