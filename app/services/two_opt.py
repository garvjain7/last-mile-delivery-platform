
def calculate_route_distance(
    route: list[int],
    distance_matrix: list[list[float]],
) -> float:
    """Calculate total distance for a route, including its return."""
    return sum(
        distance_matrix[route[i]][route[i + 1]]
        for i in range(len(route) - 1)
    )


def two_opt(
    route: list[int],
    distance_matrix: list[list[float]],
) -> list[int]:
    """
    Improve a route using 2-opt.

    The first and last nodes are kept fixed.
    Node 0 can represent the warehouse.
    """
    if len(route) < 4:
        return route.copy()

    best_route = route.copy()
    best_distance = calculate_route_distance(
        best_route, distance_matrix
    )

    improved = True

    while improved:
        improved = False

        for i in range(1, len(best_route) - 2):
            for j in range(i + 1, len(best_route) - 1):
                candidate = (
                    best_route[:i]
                    + best_route[i:j + 1][::-1]
                    + best_route[j + 1:]
                )

                candidate_distance = calculate_route_distance(
                    candidate, distance_matrix
                )

                if candidate_distance < best_distance:
                    best_route = candidate
                    best_distance = candidate_distance
                    improved = True
                    break

            if improved:
                break

    return best_route
