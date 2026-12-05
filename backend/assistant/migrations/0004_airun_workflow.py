from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("assistant", "0003_proposal_guard")]

    operations = [
        migrations.AddField(
            model_name="airun",
            name="workflow",
            field=models.CharField(blank=True, default="", max_length=24),
        ),
    ]
