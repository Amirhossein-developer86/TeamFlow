# Full-text search (section 8): GIN indexes on the weighted `tsvector` of the text.
# The expressions are written out here on purpose and must stay equal to the
# vectors of apps/projects/search.py (config "simple": no stemming, no stop words,
# the same for Persian and English).

from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVector
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('comments', '0001_initial'),
    ]

    operations = [
        migrations.AddIndex(
            model_name='comment',
            index=GinIndex(
                SearchVector('body', weight='A', config='simple'),
                name='comment_fts_gin_idx',
            ),
        ),
    ]
