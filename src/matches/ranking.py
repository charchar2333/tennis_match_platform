from collections import Counter

from django.db.models import F, Q

from matches.models import Fixture


def published_results(tournament):
    return Fixture.objects.filter(
        tournament=tournament, tournament__published=True,
        schedule_published=True, result_published=True,
    ).exclude(player_a_id=F("player_b_id")).filter(
        Q(winner_id=F("player_a_id")) | Q(winner_id=F("player_b_id"))
    ).select_related("player_a", "player_b", "winner").order_by("scheduled_at", "pk")


def standings(results):
    points = Counter()
    for fixture in results:
        points[fixture.winner] += 1
        points[fixture.loser] += 0
    previous_points = None
    rank = 0
    for position, (player, score) in enumerate(points.most_common(), start=1):
        if score != previous_points:
            rank = position
        yield {"rank": rank, "player": player, "points": score}
        previous_points = score
