import re

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import CASCADE
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from mptt.fields import TreeForeignKey
from mptt.models import MPTTModel

from judge.models.profile import Organization, Profile

__all__ = ['MiscConfig', 'validate_regex', 'NavigationBar', 'BlogPost', 'BlogPostTag']


class MiscConfig(models.Model):
    key = models.CharField(max_length=30, verbose_name=_('key'), unique=True)
    value = models.TextField(verbose_name=_('value'), blank=True)

    def __str__(self):
        return self.key

    class Meta:
        verbose_name = _('configuration item')
        verbose_name_plural = _('miscellaneous configuration')


def validate_regex(regex):
    try:
        re.compile(regex, re.VERBOSE)
    except re.error as e:
        raise ValidationError('Invalid regex: %s' % e.message)


class NavigationBar(MPTTModel):
    class Meta:
        verbose_name = _('navigation item')
        verbose_name_plural = _('navigation bar')

    class MPTTMeta:
        order_insertion_by = ['order']

    order = models.PositiveIntegerField(db_index=True, verbose_name=_('order'))
    key = models.CharField(max_length=10, unique=True, verbose_name=_('identifier'))
    label = models.CharField(max_length=20, verbose_name=_('label'))
    path = models.CharField(max_length=255, verbose_name=_('link path'))
    regex = models.TextField(verbose_name=_('highlight regex'), validators=[validate_regex])
    parent = TreeForeignKey('self', verbose_name=_('parent item'), null=True, blank=True,
                            related_name='children', on_delete=models.CASCADE)
    permission = models.CharField(max_length=100, blank=True, verbose_name=_('required permission'),
                                  help_text=_('Only show this item to users with this permission, '
                                              'e.g. judge.approve_user. Leave empty to show it to everyone.'))

    def __str__(self):
        return self.label

    def is_visible_to(self, user):
        return not self.permission or user.has_perm(self.permission)

    @property
    def pattern(self, cache={}):
        # A cache with a bad policy is an alias for memory leak
        # Thankfully, there will never be too many regexes to cache.
        if self.regex in cache:
            return cache[self.regex]
        else:
            pattern = cache[self.regex] = re.compile(self.regex, re.VERBOSE)
            return pattern


class BlogPostTag(models.Model):
    name = models.CharField(_('name'), max_length=40, unique=True)
    slug = models.SlugField(_('slug'), max_length=50, unique=True)

    class Meta:
        verbose_name = _('blog tag')
        verbose_name_plural = _('blog tags')
        ordering = ['name']

    def __str__(self):
        return self.name


class BlogPost(models.Model):
    title = models.CharField(verbose_name=_('post title'), max_length=100)
    authors = models.ManyToManyField(Profile, verbose_name=_('authors'), blank=True)
    slug = models.SlugField(verbose_name=_('slug'))
    visible = models.BooleanField(verbose_name=_('public visibility'), default=False)
    sticky = models.BooleanField(verbose_name=_('sticky'), default=False)
    publish_on = models.DateTimeField(verbose_name=_('publish after'))
    content = models.TextField(verbose_name=_('post content'))
    summary = models.TextField(verbose_name=_('post summary'), blank=True)
    og_image = models.CharField(verbose_name=_('OpenGraph image'), default='', max_length=150, blank=True)
    score = models.IntegerField(verbose_name=_('votes'), default=0)
    global_post = models.BooleanField(verbose_name=_('global post'), default=False,
                                      help_text=_('Display this blog post at the homepage.'))
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, verbose_name=_('organization'),
                                     related_name='post_author_org', blank=True, null=True, db_index=True)
    tags = models.ManyToManyField('BlogPostTag', related_name='posts', verbose_name=_('tags'), blank=True)

    def __str__(self):
        return self.title

    def vote(self, delta):
        self.score += delta
        self.save(update_fields=['score'])

        # Only update contributions for global and personal posts
        if self.visible and self.organization is None:
            for author in self.authors.all():
                # Blog votes are counted as comment votes
                author.update_contribution_points(delta * settings.VNOJ_CP_COMMENT)

    def get_absolute_url(self):
        return reverse('blog_post', args=(self.id, self.slug))

    def can_see(self, user):
        # Post is public
        if self.visible and self.publish_on <= timezone.now():
            # Post is private to an organization
            if self.organization:
                if not user.is_authenticated:
                    return False
                if user.profile.organizations.filter(id=self.organization.pk).exists():
                    return True
                return self.is_editable_by(user)

            # Global or personal post should always be visible
            return True

        # Post is not public
        return self.is_editable_by(user)

    def is_editable_by(self, user):
        if not user.is_authenticated:
            return False
        if user.has_perm('judge.edit_all_post'):
            return True
        if self.organization:
            return self.organization.is_admin(user.profile) and \
                user.has_perm('judge.edit_organization_post') and \
                self.authors.filter(id=user.profile.id).exists()
        return self.authors.filter(id=user.profile.id).exists()

    class Meta:
        permissions = (
            ('edit_all_post', _('Edit all posts')),
            ('edit_organization_post', _('Edit organization posts')),
            ('mark_global_post', _('Mark post as global')),
            ('pin_post', _('Pin post')),
            ('manage_magazine_post', _('Manage magazine blog posts')),
        )
        verbose_name = _('blog post')
        verbose_name_plural = _('blog posts')


class BlogVote(models.Model):
    voter = models.ForeignKey(Profile, related_name='voted_blogs', on_delete=CASCADE)
    blog = models.ForeignKey(BlogPost, related_name='votes', on_delete=CASCADE)
    score = models.IntegerField()

    class Meta:
        unique_together = ['voter', 'blog']
        verbose_name = _('blog vote')
        verbose_name_plural = _('blog votes')


class UISwitch(models.Model):
    """
    One change of the interface by a user. Rows are only ever added, so the whole history of somebody who goes
    back and forth stays; the answer to the question is stored on the switch it was asked after.
    """
    CLASSIC = 'classic'
    MODERN = 'modern'
    VERSIONS = (
        (CLASSIC, _('Classic UI')),
        (MODERN, _('Modern UI')),
    )

    REASONS = (
        ('habit', _('I am just used to the old one')),
        ('find', _('Hard to find things')),
        ('read', _('Hard to read')),
        ('bug', _('Something is broken')),
    )

    user = models.ForeignKey(Profile, verbose_name=_('user'), related_name='ui_switches', on_delete=models.CASCADE)
    version = models.CharField(max_length=10, verbose_name=_('switched to'), choices=VERSIONS)
    time = models.DateTimeField(verbose_name=_('time'), auto_now_add=True)
    page = models.CharField(max_length=255, verbose_name=_('page'), help_text=_('Path only, without the query.'))
    asked = models.BooleanField(verbose_name=_('asked for a reason'), default=False)
    reason = models.CharField(max_length=10, verbose_name=_('reason'), choices=REASONS, blank=True)
    note = models.CharField(max_length=255, verbose_name=_('note'), blank=True)

    class Meta:
        verbose_name = _('interface switch')
        verbose_name_plural = _('interface switches')

    def __str__(self):
        return f'{self.user_id}: {self.version}'
